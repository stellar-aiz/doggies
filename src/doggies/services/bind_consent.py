"""project 設定の ``plugins.*.bind`` を、利用者の承認のうえで檻に rw で開けるための判定（#2442、#2421 子 ②）。

3 つの事実を突き合わせて「この turn で開けるフォルダ」を決める。

1. **提案**: project 層の ``settings.json``（``{project}/.doggies/settings.json``）の ``plugins.<name>.bind``。
   LLM が書ける場所なので、書いてあるだけでは「お願い」（#2421 意思決定 3）。org / user 層は見ない
   （個人設定の bind が project に混ざらないように）。
2. **承認**: ``~/.doggies/config/binds.json``（LLM が書けない user scope）。キーは project の正準パス
   （``project_registry._canon``。registry に id は無い）。承認は turn の外で取る（``doggies project bind
   approve`` / 対話 TUI の起動時 / desktop のダイアログ。#2442 意思決定 3）。
3. **縛り**: ``paths.managed_repos_dir()``（``~/.doggies/repos``）の配下で root そのものでない、``resolve()``
   後も配下、台帳にある他の bind（他 project 含む）と親子どちらの方向にも重ならない（同一 path は許して
   warning。意思決定 5）、実在するディレクトリ。

開くのは 1 かつ 2 かつ 3 を満たすものだけ。settings から消えれば閉じる（台帳は残る）。再追加は再承認なし。
``project relink`` はキーが変わるので再承認。

判定（``Resolution``）は host が作り、``encode`` / ``decode`` で confined 子へ argv で渡す
（``plugin_skills`` の配送の報告と同型。子は ``~/.doggies/config/`` を読めない）。
"""

from __future__ import annotations

import json
import os
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from doggies.models.settings import Settings
from doggies.paths import DOGGIES_DIR, managed_repos_dir, user_config_dir
from doggies.services.json_store import read_json_dict, write_json_atomic
from doggies.services.project_registry import canonical_path

#: 判定の報告の版。子が読めない形なら ``handoff_invalid`` として記録し、何も開かない。
RESOLUTION_VERSION = 1

#: RunLog の event 名（共有の診断の手引き ``core/doctor/common.md`` の語彙）。
RESOLVED_EVENT = "bind_resolved"

#: 台帳のファイル名（``~/.doggies/config/`` 直下）。
LEDGER_NAME = "binds.json"

#: 拒否の理由（``Resolution.refused[].reason``）。
REASON_OUTSIDE_REPOS = "outside_managed_repos"  # ~/.doggies/repos の配下でない（root そのものを含む）
REASON_ESCAPES = "symlink_escapes"  # resolve 後に配下から抜ける
REASON_OVERLAPS = "overlaps_existing_bind"  # 台帳の既存 bind と親子どちらかの方向で重なる
REASON_MISSING = "not_a_directory"  # 実在しない・ディレクトリでない
REASON_HANDOFF_MISSING = "handoff_missing"
REASON_HANDOFF_INVALID = "handoff_invalid"


@dataclass
class Resolution:
    """1 回の判定。``opened`` が檻に開く path（正準パス）。"""

    opened: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    #: ``pending`` と同じ並びの正準パス（承認画面が「宣言の綴り」と「実際に開く場所」を両方見せるため。
    #: symlink で別の場所を指す宣言を、綴りだけ見て承認しないように）。
    pending_resolved: list[str] = field(default_factory=list)
    refused: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def roots(self) -> tuple[Path, ...]:
        return tuple(Path(p) for p in self.opened)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": RESOLUTION_VERSION,
            "opened": list(self.opened),
            "pending": list(self.pending),
            "pending_resolved": list(self.pending_resolved),
            "refused": [dict(r) for r in self.refused],
            "warnings": list(self.warnings),
        }


def _expand(raw: str | Path, *, home: Path | None) -> str:
    """``~`` を ``home``（省略時は ``Path.home()``）で展開した綴り。"""
    text = str(raw)
    base = home if home is not None else Path.home()
    if text == "~":
        return str(base)
    if text.startswith("~/"):
        return str(base / text[2:])
    return os.path.expanduser(text)


def _canon(path: str | Path, *, home: Path | None = None) -> str:
    """展開（``home`` の seam）→ ``project_registry.canonical_path``（resolve → NFC）。レジストリと同じ導出。"""
    return canonical_path(_expand(path, home=home))


def _declared(raw: str, *, home: Path | None) -> str:
    """展開 → normpath → NFC（symlink は辿らない。宣言の綴りが配下かを見るため）。"""
    return unicodedata.normalize("NFC", os.path.normpath(_expand(raw, home=home)))


def project_key(project_dir: str | Path) -> str:
    """台帳のキー（project の正準パス）。"""
    return _canon(project_dir)


def ledger_path(*, home: Path | None = None) -> Path:
    return user_config_dir(home) / LEDGER_NAME


def load_ledger(*, home: Path | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    """``{project_key: {path: {approved_at}}}``。無い・壊れている・読めない（confined 子）は空。"""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for key, entries in read_json_dict(ledger_path(home=home)).items():
        if isinstance(entries, dict):
            out[str(key)] = {str(p): (dict(v) if isinstance(v, dict) else {}) for p, v in entries.items()}
    return out


def _save_ledger(ledger: dict[str, dict[str, dict[str, Any]]], *, home: Path | None = None) -> None:
    write_json_atomic(ledger_path(home=home), ledger)


def proposed(project_dir: str | Path) -> list[str]:
    """project 層の ``settings.json`` の ``plugins.*.bind``（生の文字列、plugin 名順・宣言順、重複は 1 つ）。"""
    path = Path(project_dir) / DOGGIES_DIR / "settings.json"
    try:
        settings = Settings.from_file(path)
    except (OSError, ValueError):
        return []
    return list(dict.fromkeys(raw for _, section in sorted(settings.plugins.items()) for raw in section.bind))


def _is_within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _check(
    raw: str, *, key: str, ledger: dict[str, dict[str, dict[str, Any]]], home: Path | None
) -> tuple[str, str | None, list[str]]:
    """縛りを通るか。``(正準パス, 拒否の理由 | None, warnings)``。``resolve`` と ``approve`` が同じ 1 本を通る。

    宣言の綴り（``~`` 展開・正規化のみ）が ``managed_repos_dir()`` の配下でなければ ``outside_managed_repos``、
    綴りは配下でも ``resolve()``（symlink を辿る）後に抜けるなら ``symlink_escapes``。root そのものはどちらも不可。
    綴りの照合は root の未解決の綴りと解決済みのどちらの配下でもよい（HOME の途中に symlink があっても
    ``~`` の宣言を拒まないため。#2487）。台帳の既存 bind（他 project 含む）と親子で重なれば
    ``overlaps_existing_bind``（同一は warning）。最後に実在（ディレクトリ）を見る。
    """
    repos = str(managed_repos_dir(home))
    canon = _canon(raw, home=home)
    declared = _declared(raw, home=home)
    if not any(
        declared != root and _is_within(declared, root) for root in (_declared("~/.doggies/repos", home=home), repos)
    ):
        return canon, REASON_OUTSIDE_REPOS, []
    if canon == repos or not _is_within(canon, repos):
        return canon, REASON_ESCAPES, []
    warnings: list[str] = []
    for other_key, entries in ledger.items():
        for other in entries:
            if other == canon:
                if other_key != key:
                    warnings.append(f"shared_with:{other_key}")
                continue
            if _is_within(canon, other) or _is_within(other, canon):
                return canon, REASON_OVERLAPS, []
    if not Path(canon).is_dir():
        return canon, REASON_MISSING, []
    return canon, None, warnings


def describe_warning(warning: str) -> str:
    """``warnings`` の 1 件を人向けに。"""
    return f"{warning}（同じフォルダを別の project も開いています）"


def resolve(project_dir: str | Path, *, home: Path | None = None) -> Resolution:
    """提案 × 承認 × 縛りから、この turn で開ける path を決める（host で呼ぶ）。提案が無ければ台帳も読まない。"""
    result = Resolution()
    raws = proposed(project_dir)
    if not raws:
        return result
    key = project_key(project_dir)
    ledger = load_ledger(home=home)
    approved = ledger.get(key, {})
    for raw in raws:
        canon, reason, warnings = _check(raw, key=key, ledger=ledger, home=home)
        if reason is not None:
            result.refused.append({"path": raw, "reason": reason})
        elif canon not in approved:
            result.pending.append(raw)
            result.pending_resolved.append(canon)
        else:
            result.opened.append(canon)
            result.warnings.extend(f"{canon}:{w}" for w in warnings)
    return result


def approve(project_dir: str | Path, path: str | Path, *, home: Path | None = None) -> tuple[str | None, list[str]]:
    """台帳に承認を書く。``(拒否の理由 | None, warnings)``。拒否なら書かない。"""
    key = project_key(project_dir)
    ledger = load_ledger(home=home)
    canon, reason, warnings = _check(str(path), key=key, ledger=ledger, home=home)
    if reason is not None:
        return reason, []
    ledger.setdefault(key, {})[canon] = {"approved_at": datetime.now().isoformat(timespec="seconds")}
    _save_ledger(ledger, home=home)
    return None, warnings


def revoke(project_dir: str | Path, path: str | Path, *, home: Path | None = None) -> bool:
    """台帳から承認を消す。消すものが無ければ ``False``。"""
    key = project_key(project_dir)
    canon = _canon(path, home=home)
    ledger = load_ledger(home=home)
    entries = ledger.get(key)
    if not entries or canon not in entries:
        return False
    del entries[canon]
    if not entries:
        del ledger[key]
    _save_ledger(ledger, home=home)
    return True


def encode(resolution: Resolution) -> str:
    return json.dumps(resolution.to_dict(), ensure_ascii=False)


def decode(raw: str | None, *, project_dir: str | Path | None = None) -> Resolution:
    """host の判定を子が読む。無い・壊れているときは何も開かず、理由を ``refused`` に残す。

    ``project_dir`` を渡すと、判定が届いていなくても project 層に提案が 1 つも無ければ「何も無い」
    （``Resolution()``）として扱う（bind を使っていない project の turn に警告を出さない）。
    """
    if raw is None:
        if project_dir is not None and not proposed(project_dir):
            return Resolution()
        return Resolution(refused=[{"path": "", "reason": REASON_HANDOFF_MISSING}])
    try:
        data = json.loads(raw)
    except ValueError:
        return Resolution(refused=[{"path": "", "reason": REASON_HANDOFF_INVALID}])
    if not isinstance(data, dict) or data.get("version") != RESOLUTION_VERSION:
        return Resolution(refused=[{"path": "", "reason": REASON_HANDOFF_INVALID}])
    return Resolution(
        opened=[str(p) for p in data.get("opened", []) if isinstance(p, str)],
        pending=[str(p) for p in data.get("pending", []) if isinstance(p, str)],
        pending_resolved=[str(p) for p in data.get("pending_resolved", []) if isinstance(p, str)],
        refused=[
            {"path": str(r.get("path", "")), "reason": str(r.get("reason", ""))}
            for r in data.get("refused", [])
            if isinstance(r, dict)
        ],
        warnings=[str(w) for w in data.get("warnings", []) if isinstance(w, str)],
    )


def approval_text(project_dir: str | Path, path: str | Path, *, home: Path | None = None) -> str:
    """承認画面の文言（CLI と TUI と desktop で同じ）。core は中身を知らないので汎用。"""
    canon = _canon(path, home=home)
    return (
        f"フォルダ {path}（{canon}）を、project {Path(project_dir).resolve()} の犬が読み書きできるようにします。\n"
        "配下にある秘密のファイル（.env・鍵・token など）も含めて、犬はそのまま読み書きできます。"
        "中身を信頼できるときだけ承認してください。"
    )
