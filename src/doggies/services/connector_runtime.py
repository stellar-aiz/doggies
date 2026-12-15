"""connector プロセスの起動と受け渡し（#2495 修正提案 2）。

**寿命**: 操作 1 つにつき 1 回起動し、要求を 1 つ処理して終わる。起動形は plugin の host 道具と同じ
``<doggies> tool exec --python <entrypoint>``（doggies 同梱のインタプリタ）。cwd は呼び出しごとの一時 dir で、
終わったら消す。

**受け渡し**: 要求は標準入力に 1 つの JSON、結果は標準出力に 1 つの JSON。ファイルにも argv にも秘密を
書かない。env は allowlist（:data:`ENV_ALLOWLIST`）で、host の env 全体・LLM の資格情報を継承しない::

    要求: {"connector_api": 1, "id": "<uuid>", "operation": "<操作>", "args": {...}, "settings": {...},
           "context": {"dog": "<犬の名前>"}}
    成功: {"id": "<同じ>", "ok": true, "ref": "<str|null>", "message": "<任意>"}
    失敗: {"id": "<同じ>", "ok": false, "error": {"code": "<分類>", "message": "<短文>"}}

``settings`` はその connector が宣言したキーの値だけ（``connector_settings.resolve``）。``context.dog`` は
投稿した犬（表示名やアイコンへの変換は connector が持つ）。操作と ``args``:

- ``post`` {text} / ``post_card`` {card} — 親メッセージを投稿し、空でない ``ref`` を返す
- ``say`` {parent, card, broadcast} / ``announce`` {parent, text} — 親への返信。空でない ``ref`` を返す。``say`` に
  ``to``（発言者の ID。``mentions`` や ``fetch`` の ``author.id`` と同じ値）があれば、その人への呼びかけを本文の先頭に
  付ける。呼びかけられないサービスと、この欄を知らない版は、無視して本文だけを送る
- ``update_card`` {ref, card} / ``delete`` {ref}
- ``upload`` {path, comment, parent} — ``path`` は送る 1 ファイルの絶対パス。``parent`` が空なら親なし
- ``test`` {post} — 疎通の確認（``doggies connector test``）。``post`` が真ならテスト投稿もする
- ``login`` {} — 人のログインで connector を準備する（``doggies connector setup``。connector.json の ``login`` が
  真のときだけ。#3506）。**この操作だけ待ち時間の上限が無い**。中止（Ctrl-C）は子孫のプロセスごと止める。成功か
  中止（``cancelled``）かの判定とログインの方法は connector の中に閉じる
- ``meeting_session`` {} — 能力 ``meeting_session`` の約束（#3506）。ブラウザで入る会議用の、ログイン済みの
  ブラウザ状態（Playwright の storage_state の JSON 文字列）を成功の応答の ``session`` で返す。ログインしていなければ
  ``login_required`` で失敗する
- ``fetch`` {cursor, out_dir} — 能力 ``conversations`` の約束（#151）。``cursor``（しおり。前回の応答の値。初回は
  ``null``）の時点から今までに増えた会話を、``out_dir``（呼び出しごとの空のフォルダ）の ``threads.jsonl`` に 1 行
  1 スレッドで書く（``core/schema/connector_thread.schema.json``）。成功の応答は ``cursor``（次のしおり。空でない
  文字列）・``threads`` と ``messages``（書いた件数）・``range`` {from, to}（見た範囲の日付）。増えた物が無ければ件数を
  0 にする。応答の ``message`` は使わない。しおりは案件フォルダに置くので、壊れた値が来たら
  ``invalid_cursor`` で失敗する。失敗の ``message`` は理由の名前（英数字と ``_``。例 ``ratelimited``）だけにし、
  本文や表示名を入れない（それ以外の形は、記録にも画面にも出さない）。どこまで遡るかと拾えない物は、connector の
  README に書く

- ``mentions`` {cursor, out_dir} — 能力 ``mentions`` の約束（#177）。``cursor`` の時点から今までに増えた、bot への
  メンションを、``out_dir`` の ``mentions.jsonl`` に 1 行 1 件で書く（``core/schema/connector_mention.schema.json``。
  スレッドの流れは ``fetch`` と同じ形で丸ごと入れる）。成功の応答は ``cursor`` と ``mentions``（書いた件数）。
  **誰のメンションでも返す**。本人のものかは本体が設定 ``user_id`` と比べて決めるので、connector は絞らない。
  初回（``cursor`` が ``null``）は 24 時間前からでよく、それより古いものは返さなくてよい。しおりと、失敗の
  ``message`` の約束は ``fetch`` と同じ。しおりは ``fetch`` と共有しない。待ち時間の上限は 60 秒なので、間に合わない
  ときは取れた所までを返す

``login`` と ``meeting_session`` と ``test`` の要求には ``data_dir``（:func:`paths.connector_data_dir`。connector が
自分で持つ物の置き場で、どの檻にも開けない。作るのは ``login`` のときだけ）も入る。中に何をどう置くかは connector が
決め、本体は読まない。``session`` の値は記録・表示しない。

``card`` は ``notifications.protocol.Card`` を dict にしたもの。``ref`` / ``parent`` はその connector が前に
返した値で、host は中身を解釈しない。サービスがメッセージの ID を返さない場合も、後の返信・更新に使える
空でない値を返す（空だと host は後続の操作を「親なし」として送らない）。

**同梱ライブラリ**: connector は自分の依存を持ち込めない（同梱の Python で動く）。標準ライブラリのほかに使えるのは、
本体が connector 向けに宣言したものだけ（#2495 D1。``pyproject.toml`` の direct 依存と spec の
``CONNECTOR_RUNTIME_MODULES``）。今は ``cryptography`` の RS256 署名（LINE WORKS の Service Account。#2494）。
例外として、doggies と同じ環境に任意の依存 ``browser``（Playwright）が入っているときだけ、connector はそれを
使ってよい（ログインの画面。#3506）。入っていなければ connector は ``dependency_missing`` で失敗する。配布物
（desktop の単一実行物）には入らない。

**成功**は「期限内に exit 0 で終わり、操作に合った ``ok: true`` を返した」ときだけ。``ok: true`` を出してから
非 0 で終わったものは結果が分からないので ``crashed`` とする。

**失敗の分類**（``connector_call`` の ``code``。doctor の語彙）: connector が返すのは
:data:`CONNECTOR_CODES`（``unsupported`` は「その操作は扱わない」）。host が付けるのは
``launch_failed``（起動できない）・``timeout``・``crashed``（exit 0 以外）・``invalid_response``（形の違う応答）・
``response_too_large``。
**再送しない**（時間切れでも）。応答が返らなかった投稿は相手に届いている可能性があり、送り直すと二重になる。
``unsupported`` は配信では失敗に数えず、``status=unsupported`` の warn として記録する
（``notifications.UnsupportedOperation``）。
時間切れ・大きすぎる応答では子孫のプロセスごと止める。stdout は読みながら上限で打ち切り、stderr は保存せず
量だけ数える。``message`` は制御文字・渡した secret・長いトークン状の文字列（エラー名は除く）を伏せ、
:data:`MAX_MESSAGE_CHARS` 字で切ってから記録・表示する（値の一致だけでは、connector が取得した access token などの
派生値を伏せられない）。
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from doggies import paths
from doggies.paths import own_binary
from doggies.services.ca_bundle import ca_bundle_env
from doggies.services.connector_settings import USER_ID, Resolution
from doggies.services.connector_store import CONNECTOR_API_VERSION, ConnectorEntry
from doggies.services.notifications.protocol import Card, DeliveryError, Ref, UnsupportedOperation
from doggies.services.runlog import current_runlog

OPERATIONS = (
    "post",
    "announce",
    "delete",
    "say",
    "post_card",
    "update_card",
    "upload",
    "test",
    "login",
    "meeting_session",
    "fetch",
    "mentions",
)

#: 前回の続きを取ってくる操作。しおりと人の発言を扱うので、失敗の ``message`` は理由の名前だけを残す。
PULL_OPERATIONS = frozenset({"fetch", "mentions"})

#: 通知の操作（``connector_call`` を ``stage=notification`` で記録する）。それ以外は ``stage=connector``。
NOTIFICATION_OPERATIONS = frozenset({"post", "announce", "delete", "say", "post_card", "update_card", "upload", "test"})

#: 要求に ``data_dir``（connector が自分で持つ物の置き場）を入れる操作（#3506）。``test`` にも入れるのは、ログインで
#: 準備する connector が疎通確認で「ログイン済みか」を確かめるため。置き場を作るのは書き込む ``login`` だけ。
DATA_DIR_OPERATIONS = frozenset({"login", "meeting_session", "test"})

#: 上限の無い操作（``login``）で、本体が終わった後に子孫が stdout を握ったまま残ったときに待つ秒数。
_ORPHAN_GRACE_S = 5.0

#: 成功に空でない ``ref`` が要る操作（後の返信・更新・削除の親になる）。
REF_OPERATIONS = frozenset({"post", "post_card", "say", "announce"})

#: connector が返せる失敗の分類。
CONNECTOR_CODES = frozenset(
    {
        "auth_failed",
        "permission_denied",
        "destination_not_found",
        "send_failed",
        "upload_failed",
        "fetch_failed",  # #151: 相手から会話を取れなかった（回数の制限・通信の失敗など）
        "invalid_cursor",  # #151: 渡したしおりを使えない（壊れている・相手の側で期限が切れた）
        "unsupported",
        "invalid_request",
        # #3506: Playwright など、操作に要る任意の依存が無い / ログインしていない / 人がログインを中止した
        "dependency_missing",
        "login_required",
        "cancelled",
    }
)

DEFAULT_TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 120.0
#: 会話の取り込みは、スレッドの数だけ相手を呼ぶ（#151）。
FETCH_TIMEOUT_S = 300.0
#: 1 分ごとに見に行くので、次の回と重ならない長さにする（#177）。
MENTIONS_TIMEOUT_S = 60.0
_TIMEOUTS = {"upload": UPLOAD_TIMEOUT_S, "fetch": FETCH_TIMEOUT_S, "mentions": MENTIONS_TIMEOUT_S}
MAX_RESPONSE_BYTES = 1 << 20
MAX_MESSAGE_CHARS = 300

#: connector に渡す env（名前の完全一致）。OS と言語の実行に要るもの・証明書・proxy だけ。
#: 檻の子の ``confinement.PASSTHROUGH_ENV`` とは別物（あちらは LLM の資格情報を含む。connector に渡してはいけない）。
ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "WINDIR",
    "PATHEXT",
    "APPDATA",
    "LOCALAPPDATA",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    # ログインの画面（#3506）。Linux の画面と、Playwright のブラウザの置き場を利用者が変えている場合だけ。
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "PLAYWRIGHT_BROWSERS_PATH",
)

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
#: 長いトークン状の文字列（access token・署名など）。値の一致で伏せられない派生値を落とす。
_TOKENISH_RE = re.compile(r"[A-Za-z0-9_\-+/=.:]{32,}")
#: ただし英字の語を ``_`` でつないだエラー名（``network_SSLCertVerificationError`` など）は伏せない。伏せると
#: connector が返した失敗の分類名が消え、記録から原因を読めない（#2581）。
_ERROR_NAME_RE = re.compile(r"[A-Za-z]+(?:_[A-Za-z]+)+")


#: :data:`PULL_OPERATIONS` の失敗の ``message`` に残してよい形（理由の名前。#151）。
_REASON_RE = re.compile(r"[A-Za-z0-9_]+")


def _hide_tokenish(match: re.Match[str]) -> str:
    text = match.group(0)
    return text if _ERROR_NAME_RE.fullmatch(text) else "***"


_CHUNK = 65536


class ConnectorCallError(DeliveryError):
    """connector の 1 回の呼び出しの失敗。``code`` は分類、文字列は ``"<code>: <message>"``（伏せ字済み）。"""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}" if message else code)


class ConnectorUnsupported(ConnectorCallError, UnsupportedOperation):
    """connector がその操作を扱わない（``unsupported``）。配信では失敗に数えず warn で記録する。"""


def connector_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}
    # 配布物の同梱 Python は既定の証明書の置き場を持たない。host の設定が無ければ certifi を指す（#2581）。
    env.update(ca_bundle_env())
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def clean_message(text: object, secrets: list[str]) -> str:
    """記録・表示してよい短文にする（secret の値・トークン状の文字列・制御文字を除き、長さを切る）。"""
    message = text if isinstance(text, str) else ""
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            message = message.replace(secret, "***")
    message = _TOKENISH_RE.sub(_hide_tokenish, _CONTROL_RE.sub(" ", message))
    return message if len(message) <= MAX_MESSAGE_CHARS else message[: MAX_MESSAGE_CHARS - 1] + "…"


def is_cursor(value: object) -> bool:
    """しおりとして次の要求に入れられる値か（空でなく、UTF-8 にできる文字列）。"""
    if not isinstance(value, str) or not value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_date(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _pull_result(operation: str, data: dict[str, Any]) -> dict[str, Any]:
    """:data:`PULL_OPERATIONS` の成功の応答を検査する（``out_dir`` に書いた中身は、それぞれの窓口が検査する）。"""
    counts = ("threads", "messages") if operation == "fetch" else ("mentions",)
    if not is_cursor(data.get("cursor")):
        raise ConnectorCallError("invalid_response", f"{operation} の成功に cursor がありません")
    for key in counts:
        if type(data.get(key)) is not int or data[key] < 0:
            raise ConnectorCallError("invalid_response", f"{operation} の成功の {key} が 0 以上の整数ではありません")
    result = {key: data[key] for key in ("cursor", *counts)}
    if operation != "fetch":
        return result
    found = data.get("range")
    if not isinstance(found, dict) or not _is_date(found.get("from")) or not _is_date(found.get("to")):
        raise ConnectorCallError("invalid_response", "fetch の成功の range が日付（from / to）ではありません")
    return {**result, "range": {"from": found["from"], "to": found["to"]}}


def _failure_message(operation: str, text: object, secrets: list[str]) -> str:
    message = clean_message(text, secrets)
    if operation in PULL_OPERATIONS and message and not _REASON_RE.fullmatch(message):
        return "connector の説明は、会話の中身を含みうるので出しません"
    return message


def _parse(stdout: bytes, request_id: str, operation: str, secrets: list[str]) -> dict[str, Any]:
    """標準出力の 1 つの JSON を検査する。形が違えば ``invalid_response``、失敗の応答なら分類で送出する。"""
    try:
        data = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ConnectorCallError("invalid_response", f"JSON として読めません（{type(exc).__name__}）") from None
    if not isinstance(data, dict) or data.get("id") != request_id or not isinstance(data.get("ok"), bool):
        raise ConnectorCallError("invalid_response", "応答の形が違います（id / ok）")
    if data["ok"]:
        ref = data.get("ref")
        if ref is not None and not isinstance(ref, str):
            raise ConnectorCallError("invalid_response", "ref が文字列ではありません")
        if operation in REF_OPERATIONS and not ref:
            raise ConnectorCallError("invalid_response", f"{operation} の成功に ref がありません")
        result: dict[str, Any] = {"ref": ref}
        if operation == "meeting_session":
            session = data.get("session")
            if not isinstance(session, str) or not session:
                raise ConnectorCallError("invalid_response", "meeting_session の成功に session がありません")
            result["session"] = session
            secrets = [*secrets, session]
        if operation in PULL_OPERATIONS:
            return {**result, **_pull_result(operation, data), "message": ""}
        result["message"] = clean_message(data.get("message"), secrets)
        return result
    error = data.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if not isinstance(error, dict) or not isinstance(code, str) or code not in CONNECTOR_CODES:
        shown = _failure_message(operation, code, secrets) or "-"
        raise ConnectorCallError("invalid_response", f"未知の失敗の分類です: {shown}")
    error_class = ConnectorUnsupported if code == "unsupported" else ConnectorCallError
    raise error_class(str(code), _failure_message(operation, error.get("message"), secrets))


def _limit(operation: str, timeout: float | None) -> float | None:
    if operation == "login":  # 人がログインし終わるのを待つので上限を持たない（#3506）
        return None
    return timeout if timeout is not None else _TIMEOUTS.get(operation, DEFAULT_TIMEOUT_S)


def invoke(
    entry: ConnectorEntry,
    resolution: Resolution,
    operation: str,
    args: dict[str, Any],
    *,
    dog: str = "",
    timeout: float | None = None,
    accept: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """``entry`` を 1 回起動して ``operation`` を頼む。成功なら ``{"ref", "message"}``、失敗は ``ConnectorCallError``。

    ``meeting_session`` の成功には ``session`` も入る（値は記録しない）。``login`` は待ち時間の上限を持たない。

    呼び出しごとに ``connector_call`` を RunLog に 1 行残す（操作・結果・分類・時間・終了コード・出力の大きさ。
    値は残さない）。``accept`` は成功の応答を記録の前に受け取り、検査と保存をする。``ConnectorCallError`` を上げれば
    その呼び出しは失敗になり、返した欄は ``connector_call`` に足す。
    """
    if operation not in OPERATIONS:
        raise ValueError(f"未知の操作です: {operation}")
    entrypoint = entry.path / str((entry.manifest or {}).get("entrypoint", ""))
    request_id = str(uuid.uuid4())
    request = {
        "connector_api": CONNECTOR_API_VERSION,
        "id": request_id,
        "operation": operation,
        "args": args,
        "settings": resolution.values,
        "context": {"dog": dog},
    }
    if operation in DATA_DIR_OPERATIONS:
        data_dir = paths.connector_data_dir(entry.name)
        if operation == "login":
            data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            data_dir.chmod(0o700)  # 先に別の権限で作られていても、本人だけが入れるようにする
        request["data_dir"] = str(data_dir)
    limit = _limit(operation, timeout)
    started = time.monotonic()
    record: dict[str, Any] = {
        "connector": entry.name,
        "revision": entry.revision,
        "operation": operation,
        "timeout_s": limit,
    }
    secrets = resolution.secrets
    if operation in PULL_OPERATIONS:
        record["cursor_updated"] = False
        # 失敗の message にしおりや本人の ID を写されても残さない。短い値は状態コードなどと偶然重なるので比べない。
        hidden = [args.get("cursor"), resolution.values.get(USER_ID)]
        secrets = [*secrets, *(value for value in hidden if isinstance(value, str) and len(value) >= 8)]
    workdir = Path(tempfile.mkdtemp(prefix="doggies-connector-"))
    try:
        run = _run(entrypoint, workdir, json.dumps(request, ensure_ascii=False).encode("utf-8"), limit)
        record.update(
            exit_code=run.exit_code,
            stdout_bytes=len(run.stdout),
            stderr_bytes=run.stderr_bytes,
            ca_bundle=run.ca_bundle,
        )
        if run.timed_out:
            waited = f"{limit:g} 秒以内に" if limit is not None else "子孫のプロセスが出力を握ったまま"
            raise ConnectorCallError("timeout", f"{waited}終わりませんでした（再送しません）")
        if run.overflow:
            raise ConnectorCallError("response_too_large", f"応答が {MAX_RESPONSE_BYTES} バイトを超えました")
        if run.exit_code != 0:
            raise ConnectorCallError("crashed", f"exit {run.exit_code} で終わりました（結果は不明。再送しません）")
        result = _parse(run.stdout, request_id, operation, secrets)
        if accept is not None:
            record.update(accept(result))
    except ConnectorCallError as exc:
        _record(record, started, ok=False, code=exc.code, message=exc.message)
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    _record(record, started, ok=True, code=None, message=result["message"])
    return result


@dataclasses.dataclass
class _Run:
    stdout: bytes = b""
    stderr_bytes: int = 0
    exit_code: int | None = None
    timed_out: bool = False
    overflow: bool = False
    #: 子が HTTPS の検証に使う root CA の出どころ（``host`` / ``certifi`` / ``none``。#2581）。
    ca_bundle: str = "none"


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    """connector と、その子孫のプロセスを止める（パイプを握ったまま残らないように）。"""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _feed(stream: IO[bytes], payload: bytes) -> None:
    try:
        stream.write(payload)
    except OSError:
        pass  # 読まずに終わった connector。結果は応答と終了コードで判定する
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _read_stdout(stream: IO[bytes], out: bytearray, result: _Run, process: subprocess.Popen[bytes]) -> None:
    while chunk := stream.read1(_CHUNK):  # type: ignore[attr-defined]
        out.extend(chunk)
        if len(out) > MAX_RESPONSE_BYTES:
            result.overflow = True
            _kill_tree(process)
            return


def _drain_stderr(stream: IO[bytes], result: _Run) -> None:
    while chunk := stream.read1(_CHUNK):  # type: ignore[attr-defined]
        result.stderr_bytes += len(chunk)


def _launch(entrypoint: Path, workdir: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    """新しいプロセスグループで起動する（止めるときに子孫ごと止められるように）。"""
    argv = [own_binary(), "tool", "exec", "--python", str(entrypoint)]
    windows = os.name == "nt"
    try:
        return subprocess.Popen(
            argv,
            cwd=workdir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if windows else 0,
            start_new_session=not windows,
        )
    except OSError as exc:
        raise ConnectorCallError("launch_failed", f"起動できません（{type(exc).__name__}）") from None


def _run(entrypoint: Path, workdir: Path, payload: bytes, limit: float | None) -> _Run:
    """起動して要求を渡し、期限まで待つ（``limit`` が ``None`` なら終わるまで待つ）。

    stdout は上限で打ち切り、stderr は数えて捨てる。

    待っている間に中断（Ctrl-C）されたら、``finally`` で子孫のプロセスごと止めてから中断を伝える。
    """
    env = connector_env()
    process = _launch(entrypoint, workdir, env)
    assert process.stdin and process.stdout and process.stderr
    result = _Run()
    if "SSL_CERT_FILE" in env:
        result.ca_bundle = "host" if "SSL_CERT_FILE" in os.environ else "certifi"
    out = bytearray()
    threading.Thread(target=_feed, args=(process.stdin, payload), daemon=True).start()
    readers = [
        threading.Thread(target=_read_stdout, args=(process.stdout, out, result, process), daemon=True),
        threading.Thread(target=_drain_stderr, args=(process.stderr, result), daemon=True),
    ]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + limit if limit is not None else None
    try:
        try:
            process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            result.timed_out = True
            _kill_tree(process)
        # 子孫が stdout を握ったまま残っていれば、期限までに読み終わらない。上限の無い操作は、本体が終わった
        # 後に残った子孫を待たない（短い猶予で読み終わらなければ止める）。
        for reader in readers:
            reader.join(max(0.0, deadline - time.monotonic()) if deadline is not None else _ORPHAN_GRACE_S)
        if any(reader.is_alive() for reader in readers):
            result.timed_out = True
            _kill_tree(process)
            for reader in readers:
                reader.join(5)
    finally:
        if process.poll() is None:
            _kill_tree(process)
            process.wait()
    result.exit_code = process.returncode
    result.stdout = bytes(out[: MAX_RESPONSE_BYTES + 1])
    return result


def _record(record: dict[str, Any], started: float, *, ok: bool, code: str | None, message: str) -> None:
    runlog = current_runlog()
    if runlog is None:
        return
    runlog.event_sync(
        "connector_call",
        stage="notification" if record.get("operation") in NOTIFICATION_OPERATIONS else "connector",
        level="info" if ok else "warn",
        ok=ok,
        code=code,
        message=message,
        duration_ms=int((time.monotonic() - started) * 1000),
        **record,
    )


def _card(card: Card) -> dict[str, Any]:
    return dataclasses.asdict(card)


class ConnectorChannel:
    """connector を ``EgressChannel`` として使う口。操作のたびに connector を 1 回起動する。"""

    def __init__(self, entry: ConnectorEntry, resolution: Resolution, *, dog: str = "") -> None:
        self._entry = entry
        self._resolution = resolution
        self._dog = dog

    def _call(self, operation: str, args: dict[str, Any]) -> Ref:
        return invoke(self._entry, self._resolution, operation, args, dog=self._dog)["ref"] or ""

    def post(self, text: str) -> Ref:
        return self._call("post", {"text": text})

    def announce(self, parent: Ref, text: str) -> Ref:
        return self._call("announce", {"parent": parent, "text": text})

    def delete(self, ref: Ref) -> None:
        self._call("delete", {"ref": ref})

    def say(self, parent: Ref, card: Card, *, broadcast: bool = False, to: str = "") -> Ref:
        """``to`` は呼びかける人の ID。本文に書いた宛先は解釈されないので、別の欄で渡す。"""
        args = {"parent": parent, "card": _card(card), "broadcast": broadcast}
        return self._call("say", {**args, "to": to} if to else args)

    def post_card(self, card: Card) -> Ref:
        return self._call("post_card", {"card": _card(card)})

    def update_card(self, ref: Ref, card: Card) -> None:
        self._call("update_card", {"ref": ref, "card": _card(card)})

    def upload(self, file_path: Path, comment: str = "", thread_ts: str = "") -> None:
        self._call("upload", {"path": str(file_path.resolve()), "comment": comment, "parent": thread_ts})
