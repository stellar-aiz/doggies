"""継続対話の会話の題名（#1963）。生成と永続化の犬非依存な機構。

継続対話 verb（shepherd correct）は、初回ターンの前にここで LLM（``chat-title`` stage、小モデル）を
1 回だけ回し、題名を wire に流す（``announce`` の ``session_titled``。#3461）。
doberman chat と husky chat は初回ターンが履歴に残った後に ``generate_or_fallback`` で 1 回だけ要約し、
失敗したら表示文の冒頭を代替題名にする（#180 / #182）。
desktop はそれを会話の一覧の行名と Agent 稼働一覧の補助表記に使う。

生成は best-effort で、timeout・
例外・不正な構造化応答はすべて ``None`` に落として本体ターンを止めない。

永続化（``write_title`` / ``load_titles`` / ``attach_titles``）は journal を持つ犬だけが使う。
置き場は犬が ``reldir`` で渡す（``services/inflight.py`` と同じ受け方）。1 run = 1 ファイル・
追記のみ・最新が勝つ形にし、read-modify-write の競合を持ち込まない（#1954 の不変則）。

犬名を持たない ``commands/`` 直下に置くのは、``edit_turn.py`` の共有ランナーと husky の両方が
呼ぶため（犬間 import はしない）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import jsonschema

from doggies.commands import chat_stages
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, current_effort_hint
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.services.llm.factory import resolve as resolve_backend
from doggies.services.llm.ports import StageSpec
from doggies.services.runlog import current_runlog

# 生成に許す時間。超えたら諦めて本体ターンへ進む。2026-09-06 の実測（haiku・Claude CLI）では
# CLI 接続 1 秒 + ターン 7〜14 秒（応答 1 行に対し output_tokens 200〜700。モデル側の推論分）
# だったので、8 秒では常に諦めてしまう。上限は「本体ターン（数十秒〜数分）の前段として許せる待ち」。
DEFAULT_TIMEOUT = 20.0

# provider の形式制約に加え、同じ schema で受信結果を検証する（#2497）。
TITLE_MAX = 30
_TITLE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "minLength": 1,
            "maxLength": TITLE_MAX,
        }
    },
    "required": ["title"],
    "additionalProperties": False,
}

Warn = Callable[[str], None]

# 生成できなかったときの代替題名の上限（会話リストの行の上限。desktop の CHAT_TITLE_MAX と同じ。#174 / #180）。
FALLBACK_MAX = 120
# desktop が添付だけの依頼に補う定型の依頼文（``desktop/src/lib/chat-attachments.ts`` の importedPrompt）。
ATTACHMENT_ONLY_PROMPT = "添付資料の内容を確認してください。"
_ATTACHMENT_MARKER = "\n\n対象パス:\n"
_ATTACHMENT_INSTRUCTION = "\n\n添付ファイルを読んでから回答してください。"


def display_text(prompt: str) -> tuple[str, bool]:
    """依頼文から添付用の内部指示を除いた表示文と、添付欄があったかを返す。

    添付欄の判定は desktop の ``splitAttachmentPrompt`` と同じにし、画面の依頼文とずらさない。
    """
    head, marker, tail = prompt.rpartition(_ATTACHMENT_MARKER)
    if marker:
        lines = tail.split(_ATTACHMENT_INSTRUCTION, 1)[0].split("\n")
        if all(line.startswith("- ") for line in lines):
            return head.strip(), True
    return prompt.strip(), False


def fallback_title(prompt: str) -> str:
    """生成できなかったときの代替題名。表示文の先頭 ``FALLBACK_MAX`` 文字（超えたら省略記号）。"""
    text, _ = display_text(prompt)
    return text[:FALLBACK_MAX] + "…" if len(text) > FALLBACK_MAX else text


class _TitleStageContext:
    """``chat-title`` stage の ``StageContext``。ツール無し・title 1 項目の構造化出力。"""

    def __init__(self, *, cwd: Path, spec: StageSpec, backend_name: str) -> None:
        self._cwd = cwd
        self._spec = spec
        self._backend_name = backend_name

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._spec.allowed_tools

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict:
        return _TITLE_SCHEMA

    def env(self) -> dict[str, str]:
        return {}


def user_turn(prompt: str) -> str:
    """title stage へ渡す user turn。依頼文を見出しの下に置き、行頭を ``/`` にしない。

    Claude CLI は user turn が ``/name`` で始まるとスキル起動として展開する（2026-09-06 実測:
    ``/<skill> …`` をそのまま渡すと skill 本文 3,000 トークン超が読み込まれた）。
    タイトル付けに skill は不要で、展開されると遅く・高くなるだけなので、見出しで前置して
    字面としての ``/name`` だけをモデルに見せる（読み替え規則は stage 本文にある）。
    """
    return f"# 依頼文\n{prompt}"


def _record_outcome(reason: str, **fields: str) -> None:
    """採否を既存 RunLog に残す。依頼文・自由文・タイトル値は複製しない。"""
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "resource",
            stage="title",
            level="info" if reason == "accepted" else "warning",
            component="chat_title",
            reason=reason,
            **fields,
        )


async def generate(
    prompt: str,
    *,
    cwd: Path,
    backend_name: str,
    warn: Warn,
    timeout: float = DEFAULT_TIMEOUT,
) -> str | None:
    """依頼文からセッションタイトルを 1 つ生成する。失敗はすべて ``None``（warn 1 行）。

    ``chat-title`` stage で backend を 1 回開いて 1 ターン回す。timeout に達したら
    ``async with`` の ``__aexit__`` で CLI 子を閉じてから ``None`` を返す。RunLog には
    ``turn_metrics``（stage="title"）を残し、追加消費を後から追える。

    **呼び出し側は ``runlog.observer`` を設定する前に呼ぶこと。** この stage も RunLog に
    ``session_id`` イベントを流すので、observer が「最初の session_id」を再開元として掴む
    実装（husky chat）では title 側の id を誤記録してしまう。
    """
    spec = chat_stages.CHAT_TITLE
    ctx = _TitleStageContext(cwd=cwd, spec=spec, backend_name=backend_name)

    async def one_turn():
        # backend の open（CLI 子の起動・初期化）も timeout の内側に置く。未ログイン等で
        # 接続段階が固まる経路を、本体ターンの前段で無期限に待たないため。
        async with resolve_backend(spec, ctx=ctx, backend_name=backend_name) as be:
            return await be.turn(user_turn(prompt))

    try:
        result = await asyncio.wait_for(one_turn(), timeout=timeout)
    except TimeoutError:
        _record_outcome("timed_out")
        warn(f"chat title skipped: timed out after {timeout:g}s")
        return None
    except Exception as e:  # noqa: BLE001 — タイトルは補助情報。失敗種別を問わず本体ターンを優先する
        _record_outcome("backend_error", error_type=type(e).__name__)
        warn(f"chat title skipped: {e}")
        return None
    record_turn_metrics(current_runlog(), stage="title", metrics=result.metrics)
    try:
        jsonschema.validate(instance=result.structured_output, schema=_TITLE_SCHEMA)
    except jsonschema.ValidationError as exc:
        # exc.message は provider の応答を含みうるので、検証規則の名前だけを残す。
        keyword = str(exc.validator)
        _record_outcome("invalid_output", validation_keyword=keyword)
        warn(f"chat title skipped: invalid structured output ({keyword})")
        return None
    assert isinstance(result.structured_output, dict)
    title = result.structured_output["title"]
    assert isinstance(title, str)
    # Codex's output_schema rejects lookaround. Check the remaining rule locally
    # after the provider has returned a structurally valid title.
    if title.isspace() or any(char in title for char in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        _record_outcome("invalid_output", validation_keyword="pattern")
        warn("chat title skipped: invalid structured output (pattern)")
        return None
    _record_outcome("accepted")
    return title


async def generate_or_fallback(
    prompt: str,
    *,
    cwd: Path,
    backend_name: str,
    warn: Warn,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[str, str]:
    """初回依頼から会話の題名を 1 つ決め、``(題名, 決め方)`` を返す（#180 / #182。doberman chat と husky chat が使う）。

    決め方は ``generated``（小型モデルで要約）/ ``fallback``（生成の失敗・タイムアウトで、
    表示文の冒頭）/ ``attachment_only``（添付だけの依頼。モデルを呼ばず定型の依頼文）。
    モデルの呼び出しは高々 1 回。中断の扱いは ``generate_in_background`` が持つ。
    """
    text, attached = display_text(prompt)
    if attached and text == ATTACHMENT_ONLY_PROMPT:
        return ATTACHMENT_ONLY_PROMPT, "attachment_only"
    value = await generate(text, cwd=cwd, backend_name=backend_name, warn=warn, timeout=timeout)
    return (value, "generated") if value else (fallback_title(prompt), "fallback")


def generate_in_background(
    prompt: str, *, cwd: Path, backend_name: str, on_decided: Callable[[str, str], None]
) -> asyncio.Task:
    """題名を裏のタスクで 1 つ決め、``on_decided(題名, 決め方)`` を必ず 1 回だけ呼ぶ（#180 / #182）。

    回答の表示も次の入力も待たせないために、会話の初回ターンが履歴に残った後で呼ぶ。中断（会話の終了）
    されたら表示文の冒頭を決め方 ``cancelled`` で渡してから中断を伝え直すので、途中で閉じても題名は残る。
    いつ呼ぶか・どこへ保存し何を通知するか・終了時に待つか打ち切るかは、呼ぶ犬が決める。
    """

    async def decide() -> None:
        try:
            title, source = await generate_or_fallback(prompt, cwd=cwd, backend_name=backend_name, warn=lambda _: None)
        except asyncio.CancelledError:
            on_decided(fallback_title(prompt), "cancelled")
            raise
        on_decided(title, source)

    return asyncio.get_running_loop().create_task(decide(), name="title")


async def announce(
    emit: Callable[[str, dict], None],
    *,
    run_id: str,
    prompt: str,
    title: str | None,
    resume_session_id: str | None,
    cwd: Path,
    backend_name: str,
    warn: Warn,
) -> str | None:
    """会話の初回ターンなら ``session_titled`` を 1 回流し、使ったタイトルを返す。

    継続対話 verb の共通手順を 1 箇所に置く: resume ターンでは何もしない（タイトルは会話に
    1 つ）。``title`` が文字列ならそのまま（決定論。correct）、``None`` なら ``prompt`` から
    生成する（husky chat / reframe）。生成できなければ流さず ``None``。
    """
    if resume_session_id is not None:
        return None
    resolved = title if title is not None else await generate(prompt, cwd=cwd, backend_name=backend_name, warn=warn)
    if resolved:
        emit("session_titled", {"run_id": run_id, "title": resolved})
    return resolved or None


def _title_path(project_dir: Path, reldir: Path, run_id: str) -> Path:
    return project_dir / reldir / f"{run_id}.json"


def write_title(
    project_dir: Path,
    reldir: Path,
    *,
    run_id: str,
    title: str,
    model: str | None,
    now: datetime | None = None,
) -> Path:
    """タイトルを ``{run_id}.json`` に 1 回書く。戻り値は書いたパス。

    ``run_id`` はタイトルを付けたターン（＝会話の初回ターン）の RunLog run_id で、
    journal の turn ファイル・in-flight マーカーと同じキー。
    """
    path = _title_path(project_dir, reldir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "title": title,
                "at": (now or datetime.now()).isoformat(timespec="seconds"),
                "model": model,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    return path


def write_title_best_effort(
    project_dir: Path,
    reldir: Path,
    *,
    warn: Warn,
    run_id: str,
    title: str,
    model: str | None,
) -> None:
    """タイトルの永続化は補助。書き込み失敗を警告に落とし、turn を失敗させない。"""
    try:
        write_title(project_dir, reldir, run_id=run_id, title=title, model=model)
    except Exception as e:  # noqa: BLE001 — 失敗種別を問わず turn の成功を優先する
        warn(f"chat title write failed: {e}")


def load_titles(project_dir: Path, reldir: Path) -> list[dict]:
    """``reldir`` の全タイトルレコードを ``at`` 昇順で返す。壊れた JSON は黙って飛ばす。"""
    titles_dir = project_dir / reldir
    if not titles_dir.is_dir():
        return []
    records: list[dict] = []
    for f in titles_dir.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get("run_id"), str) and isinstance(data.get("title"), str):
            records.append(data)
    records.sort(key=lambda t: (str(t.get("at", "")), t["run_id"]))
    return records


def attach_titles(chats: list[dict], titles: list[dict]) -> list[dict]:
    """束ねたセッション列に ``title: str | None`` を付ける純関数。

    セッション内の turn の ``run_id`` を持つタイトルレコードのうち、``at`` が最新のものが
    勝つ（``titles`` は ``load_titles`` の昇順なので後勝ちで上書きすればよい）。該当が無い
    セッション（この機構より前の履歴・生成に失敗した会話）は ``None``。
    """
    out: list[dict] = []
    for chat in chats:
        run_ids = {turn.get("run_id") for turn in chat.get("turns", [])}
        matched = [t for t in titles if t["run_id"] in run_ids]
        out.append({**chat, "title": matched[-1]["title"] if matched else None})
    return out


def declared_model(backend_name: str) -> str | None:
    """``chat-title`` stage が backend に宣言しているモデル名（永続化の ``model`` に書く）。"""
    models = chat_stages.CHAT_TITLE.models
    return getattr(models, backend_name)
