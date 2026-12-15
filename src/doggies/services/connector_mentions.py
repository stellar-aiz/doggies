"""能力「メンションの受け取り」（``mentions``）の窓口（#177）。

:func:`receive_mentions` は、1 回で「前回から今までに増えた、bot へのメンション」を受け取り、
**この端末の利用者本人の、24 時間以内のものだけ**を案件に置く。:func:`find_unanswered` は、置き場から、まだ応えて
いないものを拾う。:func:`list_mentions` は一覧に出す物を、:func:`send_reply` は返事を 1 回だけ送る。答えのファイルを
読み書きするのは :func:`read_answer` と :func:`write_answer`。渡す先を決めること、答えを作ること、送ってよいかの判断は、
ここでは行わない（``commands/react`` と、答える犬）。

**本人だけ**: 発言者の ID を connector の設定 ``user_id``（``connector_settings.USER_ID``）と比べる。表示名は
使わない。ほかの人のメンションに応えると、案件の中身を引き出され、同じ案件を開いている人の doggies と返事が重なる。
未設定なら connector を呼ばない。ID は端末の側（org 層か user 層）だけに置く。共有される案件フォルダの層で宣言した
connector は使わない。

**置き場は利用者ごと**: ``<project>/.doggies/connector/<name>/mentions/<user_id の sha256 の先頭 16 字>/``。
案件フォルダは同期で共有されうる。しおりを 1 つにすると、先に見に行った人がほかの人の分まで読み進め、その人に
届かなくなる。

- ``state.json``: しおりと宛先の照合値。会話の取り込みの ``fetch.json`` とは別（共有すると、互いに取りこぼす）
- ``answers/<メンションと同じ名前>.json``: そのメンションへの答え（書くのは ``commands/react`` だけ）。``status`` は
  ``draft`` / ``failed`` / ``sending`` / ``sent`` / ``unconfirmed``（送れたか分からない）/ ``discarded``。``failed`` で
  ``attempts`` が :data:`MAX_ATTEMPTS` 未満のとき以外は、もう応えない。読めないときも、二重の返事になるので応えない
- ``<id の sha256 の先頭 32 字>.json``: 受け取ったメンション 1 件（``connector_mention.schema.json``）。同じ ID が
  もう一度来ても置き直さない。しおりより先に置くので、途中で強制終了されると、どの回の結果にも数えられずに残りうる。
  まだ応えていないものは、:class:`Received` ではなく置き場から拾う

しおり・検査・一時フォルダの扱いは会話の取り込みと同じ（``connector_conversations``）。

記録は ``connector_mentions``（始める前の判定）と ``connector_call``（件数と、残さなかった数）。本文・名前・ID・しおりは
残さない。
"""

from __future__ import annotations

import functools
import hashlib
import json
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from doggies import paths
from doggies.services.connector_conversations import (
    OUT_DIR_PREFIX,
    checked_dir,
    connection_of,
    invalid_result,
    not_ready,
    parse_rows,
    read_cursor,
    read_result,
    remove_leftovers,
    schema_error,
    thread_error,
    write_file,
)
from doggies.services.connector_runtime import ConnectorCallError, ConnectorChannel, invoke
from doggies.services.connector_settings import USER_ID, Resolution, declared_settings, resolve
from doggies.services.connector_store import MENTIONS, NOTIFICATION, ConnectorEntry, ConnectorError
from doggies.services.notifications.protocol import Block, Card
from doggies.services.runlog import current_runlog

MENTIONS_NAME = "mentions.jsonl"
STATE_NAME = "state.json"
#: これより前のメンションには応えない（Desktop を閉じていた間の分をさかのぼる長さ）。
KEEP_FOR = timedelta(hours=24)
ANSWERS_DIR = "answers"
#: 1 件のメンションに答えを作ろうとする回数。超えたら、同じ失敗で費用がかさまないように打ち切る。
MAX_ATTEMPTS = 2
#: 置き場のメンション 1 件の大きさの上限。
_MAX_MENTION_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class Found:
    """置き場のメンション 1 件。``sha256`` は確かめた中身。"""

    path: Path
    sha256: str


@dataclass(frozen=True)
class Received:
    """1 回の受け取りの結果。

    ``placed`` は新しく置いたメンションと、置いた中身の sha256（案件のフォルダは同期先からも書けるので、この回に受け
    取った物だと後で確かめられるようにする）。``others``（ほかの人）・``expired``（24 時間より前）・``duplicates``（前に
    置いてある）は残さなかった数。``start`` はどこから取ったか（:func:`connector_conversations.read_cursor`）。
    ``connection`` は受け取ったときの宛先の照合値（:func:`send_reply` に渡す）。
    """

    placed: list[Found]
    others: int
    expired: int
    duplicates: int
    start: str
    connection: str

    @property
    def paths(self) -> list[Path]:
        return [found.path for found in self.placed]


@functools.lru_cache(maxsize=1)
def _validator() -> Any:
    import jsonschema

    from doggies.assets import SCHEMA_DIR

    schema = json.loads((SCHEMA_DIR / "connector_mention.schema.json").read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def _mention_error(row: Any) -> str | None:
    """メンションの形の不備（値は入れない）。適合なら ``None``。"""
    error = schema_error(_validator(), row)
    if error is not None:
        return error
    error = thread_error(row["thread"])
    if error is not None:
        return f"thread の {error}"
    try:
        datetime.fromisoformat(row["at"])
    except ValueError:
        return "$.at: 時刻として読めません"
    if all(message["id"] != row["id"] for message in row["thread"]["messages"]):
        return "$.id: thread の中にありません"
    return None


def _author_id(mention: dict[str, Any]) -> str:
    return next(m["author"]["id"] for m in mention["thread"]["messages"] if m["id"] == mention["id"])


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def _file_name(mention: dict[str, Any]) -> str:
    return f"{_digest(mention['id'])[:32]}.json"


def _store(base: Path, mentions: list[dict[str, Any]], state: dict[str, str]) -> tuple[list[Found], int]:
    """初めて見るメンションを置いてから、しおりを更新する。``(置いた物, 前に置いてあった数)``。

    しおりを書けなければ置いた物を消す（次に同じ所から取り直すため）。
    """
    placed: list[Found] = []
    duplicates = 0
    try:
        base.mkdir(parents=True, exist_ok=True)
        for mention in mentions:
            # 宛先は混ぜない（設定を変えた後に同じメンションを置き直すと、返事が二重になる）。全部の桁を使わないのは、
            # Windows のパスの長さの上限に、深い案件フォルダでも収めるため。
            target = base / _file_name(mention)
            if paths.is_link(target) or target.exists():
                duplicates += 1
                continue
            content = json.dumps(mention, indent=2).encode("ascii")
            write_file(target, content)
            placed.append(Found(target, hashlib.sha256(content).hexdigest()))
        write_file(base / STATE_NAME, json.dumps(state, indent=2).encode("ascii"))
    except OSError as exc:
        for found in placed:
            try:
                found.path.unlink(missing_ok=True)
            except OSError:
                pass  # 残っても、次の回に「前に置いてある」として数える
        raise ConnectorCallError("store_failed", f"メンションを案件に置けません（{type(exc).__name__}）") from exc
    return placed, duplicates


def _record(status: str, entry: ConnectorEntry, resolution: Resolution, **fields: Any) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "connector_mentions",
            stage="connector",
            level="info" if status == "ready" else "warn",
            connector=entry.name,
            **{**resolution.log_fields(), "status": status},
            **fields,
        )


def _own_id(entry: ConnectorEntry, resolution: Resolution) -> str:
    """この端末の利用者の ID。宣言か値が無ければ :class:`ConnectorError`。"""
    spec = next((s for s in declared_settings(entry) if s.key == USER_ID), None)
    if spec is None or spec.layer != "org" or spec.type != "string":
        raise ConnectorError(
            "user_id_undeclared",
            f"{entry.name} の connector.json に、利用者の ID を入れる設定 {USER_ID}（layer が org の string）が"
            "ありません。何も呼んでいません",
        )
    value = str(resolution.values.get(USER_ID, "")).strip()
    if not value:
        layer = " --layer user" if resolution.org_group == "user" else ""
        raise ConnectorError(
            "no_user_id",
            f"自分のチャットの ID が未設定なので、誰のメンションかを決められません。何も呼んでいません。"
            f"`doggies project settings set <project> {spec.dotted} <自分の ID>{layer}` で入れられます",
        )
    return value


def _my_folder(project: Path, entry: ConnectorEntry, resolution: Resolution) -> tuple[str, Path]:
    """この端末の利用者の ID と、その人の置き場。"""
    own_id = _own_id(entry, resolution)
    return own_id, checked_dir(project, entry.name, MENTIONS, _digest(own_id)[:16])


def receive_mentions(project: Path, entry: ConnectorEntry, *, dog: str) -> Received:
    """``entry`` の宛先から、前回から今までに増えた本人のメンションを受け取る。失敗は :class:`ConnectorError`。"""
    resolution = resolve(project, entry)
    if entry.status == "installed" and not entry.provides(MENTIONS):
        _record("no_capability", entry, resolution)
        raise ConnectorError(
            "no_capability",
            f"{entry.name} はメンションの受け取り（能力 {MENTIONS}）を提供していません。何も呼んでいません",
        )
    if not resolution.ready:
        _record(resolution.status, entry, resolution)
        raise not_ready(entry, resolution)
    try:
        own_id, base = _my_folder(project, entry, resolution)
    except ConnectorError as exc:
        _record(exc.detail_code, entry, resolution)
        raise
    connection = connection_of(project, entry, resolution)
    cursor, start = read_cursor(base / STATE_NAME, connection)
    _record("ready", entry, resolution, cursor=start, **remove_leftovers())

    out_dir = Path(tempfile.mkdtemp(prefix=OUT_DIR_PREFIX))
    received: list[Received] = []

    def accept(result: dict[str, Any]) -> dict[str, Any]:
        try:
            rows = parse_rows(read_result(out_dir, MENTIONS_NAME), MENTIONS_NAME, _mention_error, key="id")
        except OSError as exc:
            raise invalid_result(f"{MENTIONS_NAME} を読めません（{type(exc).__name__}）") from exc
        if len(rows) != result["mentions"]:
            raise invalid_result(f"件数が合いません（応答: {result['mentions']} 件、実際: {len(rows)} 件）")
        mine = [row for row in rows if _author_id(row) == own_id]
        oldest = datetime.now(UTC) - KEEP_FOR
        recent = [row for row in mine if datetime.fromisoformat(row["at"]) >= oldest]
        placed, duplicates = _store(base, recent, {"connection": connection, "cursor": result["cursor"]})
        done = Received(placed, len(rows) - len(mine), len(mine) - len(recent), duplicates, start, connection)
        received.append(done)
        return {
            "mentions": len(rows),
            "received": len(placed),
            "others": done.others,
            "expired": done.expired,
            "duplicates": duplicates,
            "cursor_updated": True,
        }

    try:
        invoke(entry, resolution, "mentions", {"cursor": cursor, "out_dir": str(out_dir)}, dog=dog, accept=accept)
    except ConnectorCallError as exc:
        hint = "次の実行で同じところから取り直します"
        if exc.code == "invalid_cursor":
            hint = f"前回の続きから取れません。{base / STATE_NAME} を消すと、次の実行で初回として取り直します"
        raise ConnectorError(exc.code, f"{entry.name} からメンションを受け取れませんでした: {exc}。{hint}") from exc
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
    return received[0]


@dataclass(frozen=True)
class Unanswered:
    """``mentions`` は古い順。``skipped`` は外した理由ごとの数。"""

    mentions: list[Found]
    skipped: dict[str, int]


def answer_path(mention: Path) -> Path:
    return mention.parent / ANSWERS_DIR / mention.name


def find_unanswered(project: Path, entry: ConnectorEntry) -> Unanswered:
    """置き場から、まだ応えていない本人のメンションを拾う。設定が足りなければ :class:`ConnectorError`。

    案件のフォルダは同期先や檻の中からも書けるので、受け取ったときと同じことを確かめ直す。
    """
    resolution = resolve(project, entry)
    if not resolution.ready:
        raise not_ready(entry, resolution)
    own_id, base = _my_folder(project, entry, resolution)
    if paths.is_link(base / ANSWERS_DIR):
        raise ConnectorError("unsafe_path", f"{base / ANSWERS_DIR} がリンクなので、読みません")
    oldest = datetime.now(UTC) - KEEP_FOR
    found: list[tuple[datetime, Found]] = []
    skipped: Counter[str] = Counter()
    for path in sorted(base.glob("*.json")):
        if path.name == STATE_NAME:
            continue
        reason, _attempts = answer_state(answer_path(path))
        try:
            if reason is not None:
                raise _Skipped(reason)
            at, sha256 = _check(path, own_id, oldest)
        except _Skipped as exc:
            skipped[str(exc)] += 1
        else:
            found.append((at, Found(path, sha256)))
    return Unanswered([item for _at, item in sorted(found, key=lambda pair: pair[0])], dict(skipped))


@dataclass(frozen=True)
class Stored:
    """置き場の本人のメンション 1 件。``expired`` は 24 時間より前。"""

    found: Found
    mention: dict[str, Any]
    expired: bool


def list_mentions(project: Path, entry: ConnectorEntry) -> list[Stored]:
    """置き場の本人のメンションを新しい順に。24 時間より前の物も入れる。受け取った物でないファイルは除く。"""
    resolution = resolve(project, entry)
    if not resolution.ready:
        raise not_ready(entry, resolution)
    own_id, base = _my_folder(project, entry, resolution)
    if paths.is_link(base / ANSWERS_DIR):
        raise ConnectorError("unsafe_path", f"{base / ANSWERS_DIR} がリンクなので、読みません")
    oldest = datetime.now(UTC) - KEEP_FOR
    stored: list[tuple[datetime, Stored]] = []
    for path in base.glob("*.json"):
        if path.name == STATE_NAME:
            continue
        try:
            at, sha256 = _check(path, own_id, None)
            mention = read_checked(path, sha256)
        except (_Skipped, OSError, ValueError):
            continue  # 理由ごとの数は、答えを作る側（find_unanswered）が記録する
        stored.append((at, Stored(Found(path, sha256), mention, at < oldest)))
    return [item for _at, item in sorted(stored, key=lambda pair: pair[0], reverse=True)]


def send_reply(
    project: Path,
    entry: ConnectorEntry,
    mention: dict[str, Any],
    text: str,
    *,
    dog: str = "",
    connection: str | None = None,
) -> str:
    """``mention`` のスレッドに、メンションした本人を宛先にして ``text`` を 1 回だけ送り、送った物の参照を返す。

    ``dog`` は答えた犬（connector が表示名に使う。案内の文のように犬が答えていなければ空）。

    宛先のチャンネルは設定で決まる（メンションのファイルからは変えられない）。失敗は ``ConnectorCallError``。
    送り直さない。``connection`` を渡すと、受け取ったときから宛先の設定が変わっていれば送らない（案件の設定は同期先
    からも書けるので、人が確かめない返事が別のチャンネルに出ないようにする）。
    """
    resolution = resolve(project, entry)
    if not resolution.ready:
        raise not_ready(entry, resolution)
    if connection is not None and connection_of(project, entry, resolution) != connection:
        raise ConnectorError(
            "connection_changed",
            "受け取った後にチャットの設定が変わったので、送りませんでした。確かめてから送ってください",
        )
    if not entry.provides(NOTIFICATION):
        raise ConnectorError("no_capability", f"{entry.name} は投稿（能力 {NOTIFICATION}）を提供していません")
    # announce は小さい補足の文字になるので、普通の大きさで出る say を使う
    card = Card((Block(kind="section", text=text),), fallback=text)
    return ConnectorChannel(entry, resolution, dog=dog).say(mention["ref"], card, to=_author_id(mention))


def _check(path: Path, own_id: str, oldest: datetime | None) -> tuple[datetime, str]:
    """応えてよいメンションの、時刻と中身の sha256。``oldest`` が無ければ、古さは見ない。"""
    try:
        content = _read_mention(path)
        mention = _parse_mention(content)
    except (OSError, ValueError) as exc:
        raise _Skipped("invalid") from exc
    if path.name != _file_name(mention):
        raise _Skipped("wrong_name")
    if _author_id(mention) != own_id:
        raise _Skipped("others")
    at = datetime.fromisoformat(mention["at"])
    if oldest is not None and at < oldest:
        raise _Skipped("expired")
    return at, hashlib.sha256(content).hexdigest()


def read_checked(path: Path, sha256: str) -> dict[str, Any]:
    """:func:`find_unanswered` が確かめたときと同じ中身のメンション。変わっていれば ``ValueError``。"""
    try:
        content = _read_mention(path)
    except _Skipped as exc:  # リンクに差し替えられた
        raise ValueError(str(exc)) from exc
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError("mention_changed")
    return _parse_mention(content)


class _Skipped(Exception):
    """応えない理由の名前（:attr:`Unanswered.skipped` のキー）。"""


def _read_mention(path: Path) -> bytes:
    if paths.is_link(path):
        raise _Skipped("link")
    with path.open("rb") as stream:
        content = stream.read(_MAX_MENTION_BYTES + 1)
    if len(content) > _MAX_MENTION_BYTES:
        raise ValueError("too_large")
    return content


def _parse_mention(content: bytes) -> dict[str, Any]:
    try:
        mention = json.loads(content.decode("utf-8"))
    except RecursionError as exc:
        raise ValueError("too_deep") from exc
    if error := _mention_error(mention):
        raise ValueError(error)
    return mention


def read_answer(path: Path) -> dict[str, Any] | None:
    """答えのファイルの中身。無ければ ``None``、リンクか読めなければ ``ValueError``。"""
    if paths.is_link(path):
        raise ValueError("link")
    try:
        answer = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, RecursionError) as exc:
        raise ValueError(type(exc).__name__) from exc
    if not isinstance(answer, dict):
        raise ValueError("not_an_object")
    return answer


def answer_state(path: Path) -> tuple[str | None, int]:
    """答えのファイルから ``(もう応えない理由, 失敗した回数)``。まだ応えてよければ理由は ``None``。"""
    try:
        answer = read_answer(path)
    except ValueError:
        return "answer_unreadable", 0
    if answer is None:
        return None, 0
    if answer.get("status") != "failed":
        return "answered", 0
    attempts = answer.get("attempts")
    if type(attempts) is not int:
        return "answer_unreadable", 0
    return ("gave_up", attempts) if attempts >= MAX_ATTEMPTS else (None, attempts)


def write_answer(path: Path, answer: dict[str, Any]) -> None:
    """答えのファイルを置き換える。呼ぶ側がメンションごとの鍵を持っていること。途中がリンクなら ``OSError``。"""
    if paths.is_link(path.parent) or paths.is_link(path):
        raise OSError(f"{path.name} の置き場がリンクです")
    path.parent.mkdir(exist_ok=True)
    write_file(path, (json.dumps(answer, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
