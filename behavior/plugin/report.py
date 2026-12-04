"""結果の出力（#3449。``result.json`` の形と前回との比較は PR #3311 の ``win_probe --suite`` を引き継ぐ）。

1 回の実行 = 1 つの結果フォルダ。``result.json`` は scenario が 1 つ終わるたびに書き直すので、途中で
落ちても終わった分が残る。終わった回は ``finished_at`` と ``exit_code`` が入る（入っていなければ、
pytest 自身の中断やエラーで最後まで進まなかった回）。製品の RunLog・session はここに複製しない。

実行環境の記録（:func:`environment`）は、どの版を・どこで・どの設定と文字起こしの手段で流したかを
辿れるようにする。設定は ``project_settings.FIELDS`` の key を毎回読むので、設定が足されれば何もしなくても
記録に載る。秘密と個人の情報（``myself.*``）は値を残さず、名前だけを残す（憲章 5）。
"""

from __future__ import annotations

import json
import platform
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from behavior.plugin.status import STATUSES
from doggies.services.build_identity import _run_git

#: 前回との差がこれ以上なら要約で知らせる（記録だけ。合否にはしない）
CER_CHANGE_NOTE = 0.05
_GIT_TIMEOUT_S = 30


def settings_snapshot(project: Path) -> dict[str, Any]:
    """user 層の設定の値（``project settings`` の key ごと）。

    秘密と ``myself.*`` は値を残さず、名前だけを ``withheld`` に並べる。
    """
    from doggies.commands.project_settings import FIELDS, get_value

    values: dict[str, Any] = {}
    withheld: list[str] = []
    for key, spec in sorted(FIELDS.items()):
        if spec.secret or key.startswith("myself."):
            withheld.append(key)
            continue
        try:
            values[key] = get_value(project, key, layer="user")
        except Exception as exc:  # noqa: BLE001 — 読めなかったことを名前と理由で残す
            values[key] = f"<読めない: {type(exc).__name__}>"
    return {"layer": "user", "values": values, "withheld": withheld}


def recognizer() -> dict[str, Any]:
    """会議後の文字起こしの手段（この PC でそろっている先頭と、試す順と、そろっていないもの）。"""
    from doggies.services import file_transcription

    found = file_transcription.plan("ja")
    return {
        "chosen": found.chosen.id if found.chosen else None,
        "candidates": [r.id for r in found.candidates],
        "unready": [r.id for r, _ in found.unready],
    }


def environment() -> dict[str, Any]:
    """結果を読む人が「どの版を・どこで・どの設定と文字起こしの手段で流したか」を辿れるようにする。"""
    here = Path(__file__).resolve().parent
    commit = _run_git(here, "rev-parse", "HEAD", timeout=_GIT_TIMEOUT_S)
    status = _run_git(here, "status", "--porcelain", timeout=_GIT_TIMEOUT_S)
    env: dict[str, Any] = {
        "commit": commit,
        # ``_run_git`` は出力が空（変更なし）でも失敗と同じ ``None`` を返す。commit が取れた（git が動く）なら、
        # status の ``None`` は「変更なし」と読む。commit も取れなければ分からない（``None``）
        "uncommitted_changes": None if commit is None else status is not None,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
    }
    readers: tuple[tuple[str, Callable[[], dict[str, Any]]], ...] = (
        ("settings", lambda: settings_snapshot(Path.cwd())),
        ("recognizer", recognizer),
    )
    for name, read in readers:
        try:
            env[name] = read()
        except Exception as exc:  # noqa: BLE001 — 記録の失敗で試験を止めない。理由は残す
            env[name] = {"error": f"{type(exc).__name__}: {exc}"}
    return env


def write(result: dict[str, Any]) -> None:
    """``result.json`` を書き直す。"""
    path = Path(result["result_dir"]) / "result.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _metrics(scenarios: dict[str, Any]) -> dict[str, dict[str, float]]:
    """scenario の詳細の ``metrics``（数値だけ）を scenario ごとに。"""
    out: dict[str, dict[str, float]] = {}
    for name, entry in scenarios.items():
        metrics = (entry.get("detail") or {}).get("metrics") or {}
        numeric = {
            str(k): float(v) for k, v in metrics.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        if numeric:
            out[name] = numeric
    return out


def previous_result(out_root: Path, result: dict[str, Any]) -> dict[str, Any] | None:
    """同じ suite・同じ PC（platform と machine）の、これより前に終わった結果のうち最も新しいもの。"""
    current = Path(result["result_dir"]).name
    env = result.get("environment") or {}
    for path in sorted(out_root.glob("*/result.json"), reverse=True):
        if path.parent.name >= current:
            continue
        with suppress(OSError, json.JSONDecodeError):
            old = json.loads(path.read_text(encoding="utf-8"))
            old_env = old.get("environment") or {}
            same_pc = all(old_env.get(k) == env.get(k) for k in ("platform", "machine"))
            if old.get("finished_at") and old.get("suite") == result["suite"] and same_pc:
                return old
    return None


def compare_with_previous(result: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any] | None:
    """前回の結果と比べた数値（誤り率など）の変化と、そのあいだに変わった設定・文字起こしの手段・版。合否には使わない。"""
    if previous is None:
        return None
    now_env, old_env = result.get("environment") or {}, previous.get("environment") or {}
    now_m, old_m = _metrics(result["scenarios"]), _metrics(previous.get("scenarios") or {})
    metrics = {
        name: {
            k: {"previous": old_m[name][k], "now": v, "change": round(v - old_m[name][k], 4)}
            for k, v in values.items()
            if k in old_m.get(name, {})
        }
        for name, values in now_m.items()
    }
    now_s = ((now_env.get("settings") or {}).get("values")) or {}
    old_s = ((old_env.get("settings") or {}).get("values")) or {}
    settings = {
        k: {"previous": old_s.get(k), "now": now_s.get(k)}
        for k in sorted(set(now_s) | set(old_s))
        if now_s.get(k) != old_s.get(k)
    }
    notable = [
        f"{name}.{k} {d['previous']}→{d['now']}"
        for name, values in metrics.items()
        for k, d in values.items()
        if k == "cer" and abs(d["change"]) >= CER_CHANGE_NOTE
    ]
    return {
        "previous_result_dir": previous.get("result_dir"),
        "metrics": {name: v for name, v in metrics.items() if v},
        "settings_changed": settings,
        "recognizer_changed": now_env.get("recognizer") != old_env.get("recognizer"),
        "commit_changed": now_env.get("commit") != old_env.get("commit"),
        "notable": notable,
    }


def summary(result: dict[str, Any]) -> str:
    """1 行の要約。"""
    counts: dict[str, int] = {}
    for entry in result["scenarios"].values():
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    parts = " / ".join(f"{k} {counts.get(k, 0)}" for k in STATUSES)
    line = f"{result['suite']}: {parts} → exit {result['exit_code']}（{result['result_dir']}）"
    notable = (result.get("compared_with_previous") or {}).get("notable")
    if notable:
        line += f" / 前回から一致率が変わった: {', '.join(notable)}"
    return line
