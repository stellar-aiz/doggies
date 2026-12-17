"""Fresh per-turn business inputs and observed file changes; no write ownership claims."""

from __future__ import annotations
import hashlib
import os
from pathlib import Path
from doggies.commands.doberman import context_files, digest, minutes_ledger, procedures
from doggies.paths import KEY_CONTEXT_DIR, is_link
from doggies.services.project_memory import discovery
from doggies.services.runlog import current_runlog

# 名簿から取り込んだ、こちら側の人物（#3621）。名簿が持ち主なので、読んで前置するだけで字数には数えない。
_TEAM_GLOBS = ("[Tt]eam.md",)


def _read_charter_context(project_dir: Path) -> str:
    """``0_KeyContext/`` の charter / stakeholder / team を ``### {name}`` 見出し付きで連結する（無ければ ""）。"""
    return _join(context_files.read_own(project_dir)[0] | context_files.read_files(project_dir, _TEAM_GLOBS)[0])


def _join(files: dict[str, str]) -> str:
    return "\n\n".join(f"### {name}\n{text}" for name, text in files.items())


def _size_section(measured: dict) -> str:
    note = context_files.describe_size(measured)
    return "# 基本文脈の字数\n" + note + ("。文字数上限を超えています" if measured["over"] else "")


def _review_section(digests: digest.Digests) -> str:
    lines = [f"- {m.path}（{m.kind_label}）" for m in digests.reviewed]
    section = f"# 未確認議事録の要点（{len(digests.reviewed)} 件）\n" + "\n".join(lines) + f"\n\n{digests.text}"
    if digests.failed:
        failed = [f"- {m.path}（{reason}）" for m, reason in digests.failed]
        section += f"\n\n# 要点を書けなかった議事録（{len(digests.failed)} 件）\n" + "\n".join(failed)
    return section


# 最初のターンに前置する手順。鍵は RunLog の ``key_context_size`` の ``procedure`` に残る名前。
_PROCEDURES = {"tidy": procedures.TIDY_KEY_CONTEXT, "create": procedures.CREATE_KEY_CONTEXT}


def _procedure(over: bool, missing: bool, allowed: bool) -> str:
    """前置する手順の名前（無ければ ``none``）。1 ターンに 1 つで、上限を超えていれば整理を先にする。"""
    if not allowed:
        return "none"
    if over:
        return "tidy"
    return "create" if missing else "none"


def _build_turn_prompt(
    prompt: str,
    project_dir: Path,
    resume_session_id: str | None,
    digests: digest.Digests | None = None,
    *,
    with_procedures: bool = True,
) -> str:
    """基本文脈は初回のみ、メモリの入口と未確認議事録の要点は継続会話でも前置する。

    メモリ本文は必要時にモデルが読む。未作成の基本文脈は従来どおり省略する。
    字数と文字数上限は毎ターン前置し、最初のターンで上限を超えていれば整理の手順も前置する（#3677）。
    超えておらず、charter・stakeholder のどちらかが無ければ、新しく作るときの決まりを前置する（Issue #296）。
    自動の更新案は ``with_procedures=False`` で、字数だけを受け取る（#3732）。
    """
    memory = discovery(project_dir)
    if memory:
        prompt = f"{memory}\n\n{prompt}"
    sections = []
    own, unreadable = context_files.read_own(project_dir)
    files = own | context_files.read_files(project_dir, _TEAM_GLOBS)[0]
    measured = context_files.size(own, unreadable)
    first = resume_session_id is None
    procedure = _procedure(measured["over"], context_files.missing_own(own, unreadable), with_procedures and first)
    if files or unreadable:
        if first and files:
            sections.append(f"# プロジェクト文脈（{KEY_CONTEXT_DIR.as_posix()}/）\n{_join(files)}")
        sections.append(_size_section(measured))
    if procedure != "none":
        sections.append(_PROCEDURES[procedure])
    if (log := current_runlog()) is not None:
        turn = "first" if first else "continued"
        context_files.log_size(log, "reframe", measured, turn=turn, procedure=procedure)
    if digests is not None:
        sections.append(_review_section(digests))
    if not sections:
        return prompt
    return "\n\n".join([*sections, f"# 依頼\n{prompt}"])


def _select_review_targets(project_dir: Path) -> list[minutes_ledger.Minutes]:
    """未反映をすべて古い順に選び、RunLog に対象を残す。0 件なら依頼を始めない。"""
    targets = minutes_ledger.unreviewed(project_dir)
    if (log := current_runlog()) is not None:
        log.event_sync("minutes_review_targets", stage="reframe", files=[m.name for m in targets], count=len(targets))
    if not targets:
        raise ValueError("未反映の議事録はありません")
    return targets


def _snapshot(project_dir: Path, rel: Path) -> dict[str, str] | None:
    """基本文脈か共有メモリの指紋集合。ディレクトリが無ければ空集合（＝作成されれば更新扱い）。"""
    root = project_dir / rel

    def walk_error(error: OSError) -> None:
        raise error

    files = []
    try:
        if any(is_link(p) for p in (root, root.parent)):
            return None
        if not root.exists():
            return {}
        for parent, dirs, names in os.walk(root, followlinks=False, onerror=walk_error):
            for name in dirs + names:
                entry = Path(parent) / name
                if is_link(entry):
                    return None
            files.extend(Path(parent) / name for name in names if name.endswith(".md"))
        if any(not entry.is_file() for entry in files):
            return None
    except OSError:
        return None
    try:
        return {str(f.relative_to(project_dir)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    except OSError:
        return None
