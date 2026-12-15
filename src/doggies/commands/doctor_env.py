# pylint: disable=too-many-lines
"""``doggies doctor env`` — 実行環境の観測（LLM を使わない純検査）。

``doctor shepherd`` が「起きた後のログを LLM に読ませる」事後診断なのに対し、こちらは
**何も起こす前に「この端末で犬はどこまで行けるか」を機械可読に出す**事前診断である。
LLM を 1 ターンも呼ばず、ファイルも一切書かない（read-only）。

## なぜ要るか

Windows で ``shepherd listen`` が動かない原因を静的解析したとき、失敗の大半が
**起きるまで見えない**形で埋まっていた:

- persistent worker（pre-meeting / バックヤードチャット）を起動できるかは、``Enforcement.launch`` が
  ``None`` かどうかで決まるのに、会議を始めて worker を起こす瞬間まで誰も知らない。
- wire（``--json``）が locale encoding で書かれるかどうかは、子プロセスの
  ``sys.stdout.encoding`` 次第なのに、desktop 側にはデコード失敗としてしか届かない。
- 人間向け console（Rich / ``print``）が CP932 外のグリフで落ちるかは、実際に犬を回して
  ``UnicodeEncodeError`` でプロセスが死ぬまで誰も知らない（#1996 の ``▶``）。
- whisper 実行系・ggml モデル・systap バイナリの解決は 3 箇所に散っており、
  「どれがどこで解決されたか」を 1 か所で見る手段が無かった。

``recent_degrade`` は直近RunLogを、``recent_pack`` は ``~/.doggies/logs/deps/`` の直近の依存パックの RunLog（#59）を、
``desktop_secret_access`` は最新desktop applogを読む
軽量な実行時診断である。いずれもLLMを使わず、既存ログをread-onlyで集計する。``plugins`` は
``plugin list`` と同じ判定（discover / manifest。``services/plugin_store``）をその場で行う（#2311）。
``connectors`` も ``connector list`` と同じ判定（``services/connector_store``）を行う（#2495）。

本コマンドはそれらを**同じ 1 回の実行で、同じ形式で**出す。判定の実装は各 service の
既存 API（``systap.is_available()`` / ``model_state`` /
``confinement.enforcements()``）をそのまま呼ぶ — ここに判定ロジックを再実装しない。
二重実装すると「doctor は OK と言うのに listen は落ちる」という最悪の観測性になる。
## 出力

``--json`` で 1 つの JSON オブジェクトを stdout へ。既定は人間向けの表を stdout へ。
セクションはそれぞれ独立に評価され、1 つが例外を投げても他は出る（環境が壊れているときほど
この出力が要るので、全部落とさない）。
"""

from __future__ import annotations

import codecs
from datetime import datetime
import importlib.metadata
import importlib.util
import json
import locale
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from doggies.services.build_identity import probe_build
from doggies.services.desktop_applog import (
    chat_attachment_rows,
    probe_chat_attachments,
    probe_project_files,
    project_file_rows,
    probe_secret_access,
    probe_lifecycle,
    lifecycle_rows,
    secret_access_rows,
)
from doggies.services import store_migration
from doggies.services.connector_store import connector_rows, probe_connectors
from doggies.services.plugin_store import plugin_rows, probe_plugins

# 認証 env の名前だけを持ち、値は絶対に出力しない（診断出力は貼り付けられて共有される）。
_AUTH_ENV_NAMES = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY")

# wire encoding の自己診断で書いてみる文字列。CP932 で表現できる日本語と、できない文字の 2 種。
# 前者は「化けるが例外にならない」、後者は「例外でプロセスが落ちる」という別々の壊れ方をする。
_ENCODING_PROBE_CP932_SAFE = "議事録の日本語テスト"
_ENCODING_PROBE_CP932_UNSAFE = "🐕"


def _safe(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """1 セクションを評価し、例外は ``error`` キーへ畳んで他セクションを巻き添えにしない。"""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001  観測が目的なので、どんな失敗も出力に載せる
        return {"error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# platform / encoding
# ---------------------------------------------------------------------------


def _env_origin(name: str) -> str | None:
    """env 変数がどこ由来かを返す（``machine`` / ``user`` / ``process`` / ``None``）。

    **これが本セクションの肝**である。エージェントやターミナルが ``PYTHONIOENCODING`` を
    注入していると wire は UTF-8 で書かれ、encoding のバグが検証中だけ消える。実際に
    Claude Code のセッションは ``PYTHONIOENCODING=utf-8:surrogateescape`` を注入しており、
    その中で測ると「問題なし」に見えてしまう（2026-08-31 実測）。値そのものではなく
    **出所**を出すことで、「今見ている環境は利用者の環境と違う」ことを検証者に気づかせる。

    Windows 以外では永続 env スコープの概念が無いので ``process`` / ``None`` だけを返す。
    """
    if os.environ.get(name) is None:
        return None
    if sys.platform != "win32":
        return "process"
    try:
        import winreg
    except ImportError:  # pragma: no cover - win32 では常に import できる
        return "process"

    def _read(root, subkey: str) -> str | None:  # noqa: ANN001
        try:
            with winreg.OpenKey(root, subkey) as key:
                return str(winreg.QueryValueEx(key, name)[0])
        except OSError:
            return None

    if _read(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment") is not None:
        return "machine"
    if _read(winreg.HKEY_CURRENT_USER, "Environment") is not None:
        return "user"
    return "process"


def _windows_code_pages() -> dict[str, Any]:
    """Windows の ANSI / OEM コードページ。``locale.getpreferredencoding`` の裏付けになる。"""
    if sys.platform != "win32":
        return {}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Nls\CodePage") as key:
            return {
                "acp": str(winreg.QueryValueEx(key, "ACP")[0]),
                "oemcp": str(winreg.QueryValueEx(key, "OEMCP")[0]),
            }
    except OSError as exc:
        return {"error": str(exc)}


def _probe_platform() -> dict[str, Any]:
    return {
        "platform": sys.platform,
        "machine": platform.machine(),
        "version": platform.version(),
        "python": platform.python_version(),
        "frozen": bool(getattr(sys, "frozen", False)),
        **_windows_code_pages(),
        "locale_preferred_encoding": locale.getpreferredencoding(False),
        # seam 適用**後**の値なので、doctor 自身の run では常に utf-8 になる（#2026）。素の
        # 端末が何だったかは ``acp`` / ``locale_preferred_encoding`` の方を見る。
        "stdout_encoding": sys.stdout.encoding,
        "stdout_isatty": sys.stdout.isatty(),
        "pythonutf8": os.environ.get("PYTHONUTF8"),
        "pythonutf8_origin": _env_origin("PYTHONUTF8"),
        "pythonioencoding": os.environ.get("PYTHONIOENCODING"),
        "pythonioencoding_origin": _env_origin("PYTHONIOENCODING"),
    }


def _probe_wire_encoding() -> dict[str, Any]:
    """wire が実際に書けるバイトを**実際に書いて**確かめる（報告ではなく実測）。

    ``sys.stdout.encoding`` を報告するだけでは弱い。消費側（desktop の ``LineBuffer``）が
    やるのは「バイト列を UTF-8 として厳密デコードする」ことなので、同じことをここで試す。
    実際の stdout を汚さないよう、同じ encoding 設定を持つ別ストリームへ書いて検証する。
    """
    encoding = sys.stdout.encoding or "utf-8"
    result: dict[str, Any] = {"encoding": encoding}

    def _roundtrip(sample: str) -> dict[str, Any]:
        try:
            raw = sample.encode(encoding)
        except UnicodeEncodeError as exc:
            # プロセスが落ちる側の壊れ方。wire に絵文字が 1 つ乗るだけで listen が死ぬ。
            return {"encodable": False, "error": str(exc)}
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            # 化ける側の壊れ方。消費側では "invalid utf-8 sequence" としてしか見えない。
            return {"encodable": True, "utf8_decodable": False, "error": str(exc)}
        return {"encodable": True, "utf8_decodable": True}

    result["japanese"] = _roundtrip(_ENCODING_PROBE_CP932_SAFE)
    result["non_cp932"] = _roundtrip(_ENCODING_PROBE_CP932_UNSAFE)
    result["ok"] = bool(result["japanese"].get("utf8_decodable") and result["non_cp932"].get("utf8_decodable"))
    return result


def _is_utf8_stream(state: dict[str, Any]) -> bool:
    """``stream_encoding_state`` の 1 件が **UTF-8 を出すか**（#2026 の desktop 転送軸）。

    別名（``utf8`` / ``UTF-8`` / ``u8``）を同一視するため ``codecs.lookup`` の正規名で比べる。
    encoding を持たない stream（テスト二重・in-memory リダイレクト）は decode を挟まないので
    互換側に倒す — ``stream_encoding_state`` が同じ理由で ``ok`` を返すのと揃える。
    """
    encoding = state.get("encoding")
    if not encoding:
        return True
    try:
        return codecs.lookup(str(encoding)).name == "utf-8"
    except LookupError:
        return False


def _probe_console_encoding() -> dict[str, Any]:
    """**人間向け** console（Rich / ``print``）が CP932 外グリフでどう壊れるかを実測する（#1996）。

    上の ``_probe_wire_encoding`` は機械向け（``--json`` の JSONL）しか見ておらず、実機で
    プロセスごと落ちた ``▶``（``post_meeting`` の進捗行）の経路 = Rich console は誰も検査して
    いなかった。そのせいで desktop の ``'cp932' codec can't encode character '▶'`` は
    「ログを読んでも原因を特定できない」失敗になっていた。

    ``--json`` で spawn された子は ``claim_jsonl_stdout()`` により人間向け出力が stderr へ
    流れるので、**stdout と stderr の両方**を見る（実機の mode a は stderr 側で起きる）。
    判定そのものは ``console_encoding.stream_encoding_state`` に一本化する（二重実装しない）。

    **2 つの判定を分けて返す**（#2026）。両者は別の壊れ方に対応しており、混ぜると
    「クラッシュはしないのに desktop からは使えない」状態（#2026 の症状）を見逃す:

    - ``verdict``: **プロセスが落ちないか**（``ok`` / ``degraded`` / ``crash_risk``）
    - ``desktop_transport``: **desktop が strict UTF-8 として読めるか**（``compatible`` /
      ``incompatible``）。desktop の ``tauri-plugin-shell`` は stdout / stderr の両方を
      strict UTF-8 で decode するため、UTF-8 以外の encoding は 1 バイトでも
      ``invalid utf-8 sequence`` になる
    """
    from doggies.commands.console_encoding import stream_encoding_state

    streams = {"stdout": stream_encoding_state(sys.stdout), "stderr": stream_encoding_state(sys.stderr)}
    verdicts = [s["verdict"] for s in streams.values()]
    # 全体 verdict は悪い方に倒す（片方でも落ちるなら犬は落ちる）。語彙は
    # console_encoding と共有し、human 表 / --json / RunLog env_snapshot で同じ文字列を使う。
    verdict = "crash_risk" if "crash_risk" in verdicts else ("degraded" if "degraded" in verdicts else "ok")
    transport_ok = all(_is_utf8_stream(s) for s in streams.values())
    return {
        **streams,
        "frozen": bool(getattr(sys, "frozen", False)),
        "verdict": verdict,
        "desktop_transport": "compatible" if transport_ok else "incompatible",
        "ok": verdict != "crash_risk" and transport_ok,
    }


# ---------------------------------------------------------------------------
# confinement
# ---------------------------------------------------------------------------


def _probe_confinement() -> dict[str, Any]:
    """有効な enforcement と、それが **one-shot / persistent のどちらを持つか**。

    ``launch`` の有無がここに出ることが本セクションの目的である。listen のバックヤードチャット /
    pre-meeting spine は persistent worker の上でしか動かないので、``launch=False`` の
    端末では会議を始める前に「チャットは答えない」と分かる。
    """
    from doggies.services import confinement

    name = confinement.active_enforcement_name()
    registered = confinement.enforcements()
    active = registered[name]
    return {
        "active": name,
        "isolation_class": active.isolation_class,
        "one_shot_run": active.run is not None,
        "persistent_launch": active.launch is not None,
        "is_confined_now": confinement.is_confined(),
        "registered": {
            n: {"one_shot_run": e.run is not None, "persistent_launch": e.launch is not None}
            for n, e in sorted(registered.items())
        },
    }


# ---------------------------------------------------------------------------
# recent runtime degrade（#2023）
# ---------------------------------------------------------------------------


def _latest_shepherd_session(logs_dir: Path) -> Path | None:
    """``logs_dir`` 配下で最も新しいセッションディレクトリ（名前降順で先頭）。

    ``RunLog.run_id`` は ``{YYYYMMDD-HHMMSS}-{run_kind}`` なので、mtime ではなく
    **名前**で並べる。同期・クラウド転送を経ると mtime は録音時刻を保証しない
    （``shepherd/recordings.py`` の ``list_recordings`` と同じ理由・同じソート）。
    """
    if not logs_dir.is_dir():
        return None
    sessions = sorted((d for d in logs_dir.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True)
    return sessions[0] if sessions else None


def _probe_recent_degrade() -> dict[str, Any]:
    """直近 1 件の shepherd セッションで launch degrade（#1453）が起きていたかを検知する。

    他の ``_probe_*`` が「今この端末で何が起こり得るか」を予測する**静的**チェックなのに
    対し、これだけが**実行時イベント**を見る（#2023）。``_launch_listen_worker``
    （``shepherd/listen.py``）が degrade 時に書く ``summary.json`` の
    ``worker_launch_degraded`` を読むだけに留め、汎用の RunLog read API
    （``read_events()`` / ``latest_run()`` 等）は ``runlog.py`` に追加しない
    （他に消費者が無い段階での汎用化は時期尚早、YAGNI）。LLM ターンは使わない。

    カレントディレクトリ（対象プロジェクト）に ``.doggies/logs/shepherd/`` が無い・
    セッションが1件も無い・``summary.json`` が読めない、いずれの場合もクラッシュせず
    ``checked: False`` / ``degraded: None`` を返す。
    """
    from doggies.paths import LOGS_DIR

    logs_dir = Path.cwd() / LOGS_DIR / "shepherd"
    session = _latest_shepherd_session(logs_dir)
    if session is None:
        return {"checked": False, "session": None, "degraded": None, "note": "shepherd セッションが見つからない"}

    summary_path = session / "summary.json"
    if not summary_path.is_file():
        return {"checked": True, "session": session.name, "degraded": None, "note": "summary.json が無い"}

    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"checked": True, "session": session.name, "degraded": None, "error": f"{type(exc).__name__}: {exc}"}

    return {
        "checked": True,
        "session": session.name,
        "degraded": bool(summary.get("worker_launch_degraded")),
    }


# ---------------------------------------------------------------------------
# recent deps pack（#59）
# ---------------------------------------------------------------------------

#: ``doggies deps ensure --pack`` の RunLog の名前（``commands/deps/pack.py`` の ``RUNLOG_DOG`` / ``RUNLOG_KIND``）。
#: 共有モジュールは ``commands/deps`` を import しない（その先が犬を import する）ので、名前だけ同じ物を持つ。
_PACK_LOGS = "deps"
_PACK_RUN_ID = re.compile(r"(\d{8}-\d{6})-pack(?:-(\d+))?")


def _pack_run_order(run: Path) -> tuple[str, int]:
    """run の新しさの順（時刻, 同じ秒の通し番号）。名前を文字列で並べると ``-pack-10`` が ``-pack-2`` より前に来る。

    通し番号の無い最初の run は 1（``RunLog`` は同じ秒の 2 本目から ``-2`` を足す）。
    """
    match = _PACK_RUN_ID.fullmatch(run.name)
    if match is None:  # 呼び手が fullmatch で絞るので来ない
        return run.name, 0
    return match.group(1), int(match.group(2) or 1)


def _read_events(path: Path) -> list[dict[str, Any]]:
    """``events.jsonl`` の行（読めない行は飛ばす）。"""
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        with suppress(json.JSONDecodeError):
            record = json.loads(line)
            if isinstance(record, dict):
                events.append(record)
    return events


def _pack_plugin_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """plugin ごとの結果。入れた（``installed`` / ``replaced``）、同じ中身が入っていて写さなかった（``unchanged``）、
    入れなかった（``refused``）を、出た順に。"""
    plugins: list[dict[str, Any]] = []
    for record in events:
        payload = record.get("payload") or {}
        if record.get("event") == "setup_pack_plugin_installed":
            plugins.append(
                {
                    "name": payload.get("name"),
                    "outcome": payload.get("outcome"),
                    "version": payload.get("version"),
                    "previous_version": payload.get("previous_version"),
                }
            )
        elif record.get("event") == "setup_pack_plugin_refused":
            plugins.append(
                {
                    "name": payload.get("name"),
                    "outcome": "refused",
                    "version": payload.get("version"),
                    "detail_code": payload.get("detail_code"),
                    "message": payload.get("message"),
                }
            )
    return plugins


def _probe_recent_pack() -> dict[str, Any]:
    """直近 1 件の依存パックからの導入（``doggies deps ensure --pack``。#59）の成否と、plugin ごとの結果。

    ``_probe_recent_degrade`` と同じく既存の RunLog（``~/.doggies/logs/deps/<日時>-pack/``）を read-only で読むだけで、
    LLM も project も要らない（導入直後の PC で失敗の理由を読むため）。run が無い・``summary.json`` が読めない、
    いずれもクラッシュせず ``checked: False`` / ``ok: None`` を返す。語彙は ``core/doctor/shared/deps-pack.md``。
    """
    from doggies.paths import LOGS_DIR

    logs_dir = Path.home() / LOGS_DIR / _PACK_LOGS
    runs = (
        sorted(
            (d for d in logs_dir.iterdir() if d.is_dir() and _PACK_RUN_ID.fullmatch(d.name)),
            key=_pack_run_order,
            reverse=True,
        )
        if logs_dir.is_dir()
        else []
    )
    if not runs:
        return {
            "checked": False,
            "run_id": None,
            "ok": None,
            "logs_dir": str(logs_dir),
            "note": "依存パックの run が無い",
        }
    run = runs[0]
    result: dict[str, Any] = {"checked": True, "run_id": run.name, "ok": None, "logs_dir": str(logs_dir)}
    try:
        summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        events = _read_events(run / "events.jsonl") if (run / "events.jsonl").is_file() else []
    except (OSError, json.JSONDecodeError) as exc:
        return {**result, "error": f"{type(exc).__name__}: {exc}"}
    started = next((e.get("payload") or {} for e in events if e.get("event") == "setup_pack_started"), {})
    succeeded = summary.get("succeeded_assets")
    failed = summary.get("failed_assets")
    result.update(
        {
            # ``succeeded_assets`` が無い = 揃える前に終わった（判定できない）。
            "ok": None if succeeded is None else not failed,
            "pack": started.get("pack") or summary.get("pack"),
            "pack_exists": started.get("pack_exists"),
            "missing_files": [
                f.get("path") for f in started.get("files") or [] if isinstance(f, dict) and not f.get("exists")
            ],
            "succeeded_assets": succeeded,
            "failed_assets": failed,
            "failed_reasons": [
                r.get("reason") if isinstance(r, dict) else r for r in summary.get("failed_reasons") or []
            ],
            "asset_errors": [
                {"asset": (e.get("payload") or {}).get("asset"), "error": (e.get("payload") or {}).get("error")}
                for e in events
                if e.get("event") == "setup_pack_asset_download_failed"
            ],
            "plugins": _pack_plugin_rows(events),
            # ``plugins/`` の直下で候補にしなかった物の名前（ファイルで置かれた plugin に気付けるように）と、
            # ``plugins/`` を読めなかった理由。古い run には無い。
            "plugins_skipped": [str(name) for name in started.get("plugins_skipped") or []],
            "plugins_error": started.get("plugins_error"),
        }
    )
    return result


# ---------------------------------------------------------------------------
# stt / systap / audio
# ---------------------------------------------------------------------------


def _probe_stt(language: str) -> dict[str, Any]:
    """会議後の文字起こしのモデル（手段の表の行が読むもの）が揃っているか。

    判定は ``shepherd setup`` の取得と同じ ``model_state``（サイズ一致）を通す。whisper.cpp の実行ファイルは
    文字起こしが使わなくなったので見ない（Windows での取得も外した）。
    """
    from doggies.models import transcription
    from doggies.models.transcription import MODELS, Purpose, model_dir, model_state

    keys = sorted(
        {
            rec.model
            for rec in transcription.RECOGNIZERS
            if Purpose.POST_MEETING in rec.purposes and rec.model is not None
        }
    )
    models: dict[str, Any] = {}
    for key in keys:
        model = MODELS[key]
        path = model_dir() / model.file
        models[key] = {"path": str(path), "name": model.file, "state": str(model_state(model, path))}
    return {"language": language, "models": models}


def _probe_systap(freshness: bool = False) -> dict[str, Any]:
    """システム音声（``[remote]``）の実行系。解決**元**まで出す。

    Windows の ``systap_binary_path`` は frozen（同梱）→ ``vendor/`` → ``cargo`` の順で
    落ちてくるので、「どれで解決したか」が分からないと、配布ビルドを検証しているのか
    手元ビルドを検証しているのかが判別できない。

    ``freshness`` は ``git log`` を起こすので ``doctor env``（:func:`collect`）だけが付ける。
    RunLog の軽量スナップショット（:func:`snapshot`）は subprocess を起こさない約束（#1751）。
    """
    from doggies.models.whisper import REPO_ROOT
    from doggies.services import systap

    path = systap.binary_path()
    origin = "unknown"
    try:
        if path.is_relative_to(REPO_ROOT / "vendor"):
            origin = "bundled" if getattr(sys, "frozen", False) else "vendor"
        elif "target" in path.parts:
            origin = "cargo-build"
    except (OSError, ValueError):
        pass
    report: dict[str, Any] = {
        "path": str(path),
        "origin": origin,
        "exists": path.exists(),
        "is_available": systap.is_available(),
        "hint": systap.unavailable_hint(),
    }
    if freshness and sys.platform == "darwin":
        report["freshness"] = _freshness_report("doggies-systap")
    return report


def _freshness_report(name: str) -> dict[str, Any]:
    """Swift バイナリの鮮度（#1751）。``state`` は fresh / stale / unknown / not_applicable。"""
    from doggies.services.swift_binaries import swift_binary_freshness

    (result,) = swift_binary_freshness((name,))
    return {
        "state": result.state,
        "reason": result.reason,
        "rebuild_cmd": result.rebuild_cmd,
        "binary_mtime": result.binary_mtime,
        "source_commit_ts": result.source_commit_ts,
    }


def _probe_speech() -> dict[str, Any]:
    """Apple SpeechAnalyzer 用の ``doggies-speech``（macOS のライブ文字起こし）。解決先と鮮度を出す。"""
    from doggies.services import speech_analyzer

    path = speech_analyzer.find_binary()
    report: dict[str, Any] = {"path": str(path) if path else None, "exists": path is not None}
    if sys.platform == "darwin":
        report["freshness"] = _freshness_report("doggies-speech")
    return report


#: ``sounddevice`` 未導入時の観測文言（#1937）。``doctor env`` の note と
#: ``shepherd listen`` 起動時の TUI / wire warning が同じ語彙を共有する
#: （二重実装すると「doctor は言っているのに listen 起動時の警告文言が違う」という
#: 観測性の穴になる）。
SOUNDDEVICE_MISSING_NOTE = "sounddevice が無いため audio.wav は保存されない（無言でスキップされる）"


def sounddevice_available() -> bool:
    """``sounddevice`` が import 可能か（#1937。core 依存だが同梱漏れの観測に残す。#2638）。"""
    return importlib.util.find_spec("sounddevice") is not None


def _probe_audio_recording() -> dict[str, Any]:
    """ローカル録音（``audio.wav``）の可否。

    ``sounddevice`` はマイクの録音（``pcm_capture.MicrophoneCapture``）に使う。core 依存（#2638）なので、
    欠けるのは同梱漏れの配布物だけ。
    ``shepherd listen``（``--join`` 無し）は起動時にも同じ判定で TUI / wire へ warning を
    1 行出す（#1937、``listen.py`` の ``run_listen`` preflight）が、こちらは事後診断用に
    「その run の環境」を ``env_snapshot`` として RunLog へ残す別経路。
    """
    available = sounddevice_available()
    return {
        "sounddevice": available,
        "local_recording": available,
        "note": None if available else SOUNDDEVICE_MISSING_NOTE,
    }


# ---------------------------------------------------------------------------
# office（資料化の最終整形）
# ---------------------------------------------------------------------------

#: **この観測がどのプロセスの視界か**を出力自体に書くための注記（#2051 / #2092）。伏せると、
#: この出力を貼られた側が「doctor は OK と言っている」を根拠に子側の警告を誤診する。
_OFFICE_SCOPE_NOTES = {
    "host": "この観測は host の視界である。shim は husky chat を開くときに host が置き、confined 子へ grant と"
    " PATH を渡すので、**通常はここが OK なら子からも見える**。",
    "confined": "この観測は confined 子の視界である。grant と PATH 注入は入っているので、"
    "**見つからない ＝ host にも無い**と読んでよい。",
}


def _probe_office() -> dict[str, Any]:
    """資料化の画像化に使う同梱 ``rhodopsin`` の解決（#2051 / #2900）。

    判定は husky の ``services/husky_office`` をそのまま呼び、**ここに探索を再実装しない**（二重実装すると
    「doctor は OK と言うのに犬は落ちる」）。``legacy_shims`` は旧版が置いた soffice / pdftoppm の shim の
    残り（#2946。husky chat を開くと host が取り下げる。残っていれば取り下げに失敗している）。

    **``spines`` には足さない**。資料化ツールの欠落は非致命（警告して先へ進む）で、
    ``run_doctor_env`` の終了コードを動かすとこの出力を前段ゲートに使う経路を巻き添えにする。
    """
    from doggies.services.confinement import is_confined
    from doggies.services.husky_office import (
        OFFICE_DIR,
        RHODOPSIN,
        find_office_tool,
        legacy_office_shims,
        office_tool_roots,
    )
    from doggies.services.husky_rhodopsin import rhodopsin_status

    # **観測地点を必ず添える**（husky chat 側の preflight とは視界が違う）。
    observed_from = "confined" if is_confined() else "host"
    return {
        "observed_from": observed_from,
        "note": _OFFICE_SCOPE_NOTES[observed_from],
        "dir": str(OFFICE_DIR),
        "tools": {RHODOPSIN: rhodopsin_status(find_office_tool(RHODOPSIN))},
        # grant の有無（#2092）。空なら子には 1 つも届いていない。``chat`` の申告と**同じ関数**から取る。
        "tool_roots": [str(root) for root in office_tool_roots()],
        "legacy_shims": legacy_office_shims(),
    }


# ---------------------------------------------------------------------------
# llm
# ---------------------------------------------------------------------------


def _probe_codex() -> dict[str, Any]:
    """同梱 Codex CLI と認証状態を調べる（資格情報の値は出さない）。

    **``shutil.which("codex")`` を見てはいけない。** codex backend が実際に起動するのは
    ``openai-codex`` が同梱する codex-cli（``codex_cli_bin`` パッケージ配下）であって、
    ユーザーが別途 PATH に入れた ``codex`` ではない（#1746。
    ``backend/codex.py`` の ``codex_cli_version_unsupported`` が指しているのも同梱版）。
    バージョンはパッケージメタデータから取れるので subprocess を起こさない。

    ``OPENAI_API_KEY`` や ``~/.codex/auth.json`` の存在は診断材料に留める。
    認証済みの判定は同梱 CLI の ``login status`` に委ねる。
    """
    info: dict[str, Any] = {}
    try:
        import codex_cli_bin

        info["codex_cli"] = str(Path(codex_cli_bin.__file__).parent)
    except ImportError:
        info["codex_cli"] = None
    try:
        info["codex_cli_version"] = importlib.metadata.version("openai-codex-cli-bin")
    except importlib.metadata.PackageNotFoundError:
        info["codex_cli_version"] = None
    info["codex_auth_file"] = (Path.home() / ".codex" / "auth.json").is_file()
    from doggies.services.llm.auth import codex_auth_status

    status = codex_auth_status()
    info["codex_auth_state"] = status.state
    info["codex_auth_reason"] = status.reason
    info["codex_auth_ok"] = status.state == "authenticated"
    return info


def _probe_settings() -> dict[str, Any]:
    """3 層の ``settings.json`` の**版**と、stamp と中身の矛盾（#2097 / 設計は #2064）。

    「設定してあるのに効かない」の原因が版であるケースを、犬を回す前に答える。出すのは
    ``too_new``（この doggies より新しい = 書き込み拒否・読み取りは継続）と ``anomalies``
    （stamp は新しいのに旧 key が残る = 古い doggies が書き戻した痕跡）で、**どちらも黙って
    直さず報告する**。症状ごとの読み方は共有の診断の手引き ``core/doctor/common.md`` が正本。

    ``Path.cwd()`` 起点なのは ``_probe_llm`` の backend 解決（#2037）と揃えるため。
    """
    from doggies.models.settings import SCHEMA_VERSION
    from doggies.services.config import settings_layer_paths

    layers = [_settings_layer_row(name, path) for name, path in settings_layer_paths(Path.cwd())]
    return {
        "current": SCHEMA_VERSION,
        "layers": layers,
        # **読めなかった層は ``ok`` を落とさない。** confined 子から ~/.doggies/config が
        # 見えないのは設計どおりで（#1646）、degradation ではない。壊れているのは
        # 「実在するのに読めた結果がおかしい」層だけなので、``exists`` で切り分ける。
        "ok": not any(row["too_new"] or row["anomalies"] or (row["exists"] and row["error"]) for row in layers),
    }


def _settings_layer_row(name: str, path: Path) -> dict[str, Any]:
    """settings 1 層分の診断行。**どんな壊れ方でも行を返す**（例外を投げない）。"""
    from doggies.models.settings import SCHEMA_VERSION, Settings

    row: dict[str, Any] = {
        "layer": name,
        "path": str(path),
        "exists": False,
        "schema_version": None,
        "too_new": False,
        "anomalies": [],
        "error": None,
    }
    try:
        settings = Settings.from_file(path)
    except FileNotFoundError:
        return row
    except PermissionError:
        # confined 子から ~/.doggies/config が見えないのは設計どおり（#1646）。壊れてはいない。
        row["error"] = "読めません（confined 実行では想定内）"
        return row
    except json.JSONDecodeError as exc:
        row["exists"] = True
        row["error"] = f"JSON として壊れています: {exc}"
        return row
    except OSError as exc:  # ENOTDIR 等。``_append_layer`` と同じく「無い層」として扱う。
        row["error"] = f"読めません: {exc}"
        return row
    row["exists"] = True
    row["schema_version"] = settings.source_version
    row["too_new"] = settings.source_version > SCHEMA_VERSION
    row["anomalies"] = list(settings.schema_anomalies)
    return row


def _probe_llm() -> dict[str, Any]:
    """LLM CLI の解決と認証情報の**有無**（値は出さない）。

    Windows の confined 子は host のユーザープロファイルを見ない（config home が
    session tmp へリダイレクトされる）ため、``claude`` にログイン済みでも子には届かず、
    認証は env 経由だけになる。ここが空なら LLM ターンは必ず失敗する。

    **backend 対称に見る**（#2037）。既定 backend をユーザーが宣言できるようになった以上、
    claude 側しか見ない probe は「codex で走る設定なのに doctor は claude の状態しか
    答えない」という穴になる。``auth_ok`` は**解決された backend の要件で判定する** ——
    以前は ``_AUTH_ENV_NAMES`` に ``OPENAI_API_KEY`` が混ざっているだけで、codex が
    まったく使えなくても ``auth_ok: true`` が出ていた。
    """
    claude = shutil.which("claude")
    info: dict[str, Any] = {
        "claude_cli": claude,
        "auth_env": {name: bool(os.environ.get(name)) for name in _AUTH_ENV_NAMES},
    }
    info["any_auth_env"] = any(info["auth_env"].values())
    # macOS / Linux では `claude login` の資格情報（Keychain / ~/.claude/.credentials.json）が
    # confined 子へ grant される（seatbelt.credential_dirs、#1106/#1598）ため、env が空でも
    # LLM は回る。ここを env だけで判定すると **macOS の開発者全員に偽の NG** を出す
    # （「doctor は NG と言うのに listen は動く」— 本モジュールが避けると宣言した状態そのもの）。
    # Windows だけは host プロファイル非到達のため env が唯一の経路（windows-tool-gate の env 構築を参照）。
    info["credentials_file"] = (Path.home() / ".claude" / ".credentials.json").is_file()
    info["keychain"] = _probe_macos_keychain() if sys.platform == "darwin" else None
    # doggies 自身が所有する長命トークン（#2006）。env が空でもここが True なら子は長命トークンで
    # 走る。**これを並べないと「desktop の設定欄に貼ったのに doctor が何も言わない」になる**
    # （#2006 原因調査 ⑤ が挙げた観測性の穴）。有無だけを見て値には触れない。
    info["doggies_keychain"] = _probe_doggies_keychain() if sys.platform == "darwin" else None
    # 解決された backend とその由来層（#2037）。cwd 起点で 3 層カスケードを引く。
    from doggies.services.llm.factory import resolve_backend_name

    backend, backend_source = resolve_backend_name(Path.cwd())
    info["backend"] = backend
    info["backend_source"] = backend_source
    info.update(_probe_codex())

    if sys.platform == "win32":
        claude_auth_ok = info["any_auth_env"]
    else:
        claude_auth_ok = (
            info["any_auth_env"] or info["credentials_file"] or bool(info["keychain"]) or bool(info["doggies_keychain"])
        )
    # 個人設定の base URL（#242）。設定しているあいだ、送る認証は API キーだけ。ログインの資格情報や
    # 長命トークンがあっても Claude は起動しないので、キーの有無だけで判定する。値は載せず、ホスト名だけ。
    from doggies.services.llm import claude_endpoint

    base_url = claude_endpoint.configured_base_url()
    info["claude_base_url_host"] = claude_endpoint.host(base_url) if base_url else None
    if base_url:
        claude_auth_ok = info["auth_env"]["ANTHROPIC_API_KEY"]
    info["claude_auth_ok"] = claude_auth_ok
    # ``auth_ok`` は「今の設定で LLM ターンが回せるか」を答える 1 個の真偽値なので、
    # 解決された backend の要件だけを見る。
    info["auth_ok"] = info["codex_auth_ok"] if backend == "codex" else claude_auth_ok
    if claude:
        try:
            # encoding を明示する。``text=True`` だけだと Windows は locale（ja-JP なら cp932）で
            # 子の出力をデコードし、UTF-8 を出す子では reader thread が UnicodeDecodeError で死ぬ。
            # その例外は **握り潰されて stdout が None になる**ため、呼び出し側には原因と無関係な
            # TypeError として現れる（2026-08-31 実測。husky setup の同型が #1478 acceptance の
            # 「原因未確定」として記録されていたもの）。診断ツールがそれを踏むわけにいかない。
            proc = subprocess.run(  # noqa: S603
                [claude, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            info["claude_version"] = proc.stdout.strip() or proc.stderr.strip() or None
        except (OSError, subprocess.SubprocessError) as exc:
            info["claude_version"] = f"error: {exc}"
    return info


def _probe_doggies_keychain() -> bool:
    """doggies 所有の長命トークンが Keychain にあるか（有無だけ。値は触らない。#2006）。

    service / account は ``services/llm/auth.py`` から引く（綴りを 2 箇所に持たない）。
    ``auth`` 側は解決の正本、ここは診断表示なので、実際に読むのは ``security`` の終了コードだけ。
    """
    from doggies.services.llm.auth import KEYCHAIN_SERVICE, LONG_LIVED_TOKEN_KEY

    try:
        proc = subprocess.run(  # noqa: S603
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", LONG_LIVED_TOKEN_KEY],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _probe_macos_keychain() -> bool:
    """macOS Keychain に `claude login` の資格情報があるか（読むのは有無だけ、値は触らない）。

    service 名は ``seatbelt._CLAUDE_KEYCHAIN_SERVICE`` と同じ実体（"Claude Code-credentials"）。
    ここで文字列を重複させるのは、seatbelt のプライベート定数へ依存しないためで、
    ずれたら ``auth_ok`` が保守的（False 側）に倒れるだけで嘘の OK にはならない。
    """
    try:
        proc = subprocess.run(  # noqa: S603
            ["security", "find-generic-password", "-s", "Claude Code-credentials"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------------------
# spine reachability
# ---------------------------------------------------------------------------


def _predict_spines(sections: dict[str, Any]) -> dict[str, Any]:
    """3 spine が今の環境で到達可能かを、上のセクションの実測値だけから導く。

    ここには新しい判定を書かない — すべて上で測った値の合成である。listen の実装が
    「worker が起きなければ pre-meeting もバックヤードチャットも無い」構造なので、
    ``persistent_launch`` が両者を同時に決める（会議中の助言の ``in_meeting`` は #3185 で ``chat`` に替わった）。
    """
    conf = sections.get("confinement", {})
    stt = sections.get("stt", {})
    audio = sections.get("audio", {})
    llm = sections.get("llm", {})

    launch = conf.get("persistent_launch")
    one_shot = conf.get("one_shot_run")
    has_auth = llm.get("auth_ok")
    stt_models = stt.get("models") or {}
    stt_ready = bool(stt_models) and all(m.get("state") == "ready" for m in stt_models.values())

    def verdict(ok: bool | None, reason: str) -> dict[str, Any]:
        return {"reachable": ok, "reason": reason}

    spines: dict[str, Any] = {}
    if launch is False:
        blocked = f"enforcement {conf.get('active')!r} が persistent worker を持たない（launch 未実装）"
        spines["pre_meeting"] = verdict(False, blocked)
        spines["chat"] = verdict(False, blocked)
    elif not has_auth:
        spines["pre_meeting"] = verdict(False, "利用可能な LLM 認証が無い（env・credentials とも）")
        spines["chat"] = verdict(False, "利用可能な LLM 認証が無い（env・credentials とも）")
    else:
        spines["pre_meeting"] = verdict(True, "worker を起動できる")
        spines["chat"] = verdict(True, "worker を起動できる")

    spines["transcription"] = verdict(
        stt_ready,
        "会議後の文字起こしのモデルが揃っている" if stt_ready else "会議後の文字起こしのモデルが未取得",
    )
    if not one_shot:
        spines["post_meeting"] = verdict(False, "one-shot run を持たない enforcement")
    elif not has_auth:
        spines["post_meeting"] = verdict(False, "利用可能な LLM 認証が無い（env・credentials とも）")
    else:
        spines["post_meeting"] = verdict(True, "one-shot で実行できる")

    spines["local_recording"] = verdict(
        audio.get("local_recording"), "sounddevice あり" if audio.get("local_recording") else "sounddevice 無し"
    )
    return spines


# ---------------------------------------------------------------------------
# entrypoint
# ---------------------------------------------------------------------------


def snapshot(language: str = "ja") -> dict[str, Any]:
    """RunLog へ埋める軽量スナップショット（#1909 ④）。``build.git``（#2232、editable 限定・
    timeout 付き・高々 1 回）を除き subprocess を起こさない。

    ``collect()`` との違いは速度契約: ``collect`` は診断コマンドとして claude CLI の起動や
    Keychain 照会（いずれも子プロセス）を許すが、こちらは **全 run の開始時に毎回**呼ばれる
    ため、純粋なファイル存在チェックと env 読みだけで数 ms で返す必要がある。ここに重い probe を
    足したくなったら ``collect`` の側へ — run 開始を遅くする観測は本末転倒である。
    事後診断（``doctor shepherd`` / 人間）が「その run の環境」を events.jsonl から
    復元できるようにするのが目的。壊れた環境でこそ要るので、セクション単位で例外を畳む。
    """
    from doggies.services import confinement

    def _conf() -> dict[str, Any]:
        name = confinement.active_enforcement_name()
        active = confinement.enforcements()[name]
        return {
            "active": name,
            "isolation_class": active.isolation_class,
            "persistent_launch": active.launch is not None,
            "is_confined_now": confinement.is_confined(),
        }

    def _auth() -> dict[str, Any]:
        return {
            "any_auth_env": any(os.environ.get(n) for n in _AUTH_ENV_NAMES),
            "credentials_file": (Path.home() / ".claude" / ".credentials.json").is_file(),
        }

    plat = _safe(_probe_platform)
    return {
        # platform は version 等を省く（summary.json と重複）。残すのは encoding 系と env の出所だけ。
        "stdout_encoding": plat.get("stdout_encoding"),
        "locale_encoding": plat.get("locale_preferred_encoding"),
        "pythonioencoding_origin": plat.get("pythonioencoding_origin"),
        "frozen": plat.get("frozen"),
        "wire_encoding_ok": _safe(_probe_wire_encoding).get("ok"),
        # 人間向け console（Rich / print）の退避状態（#1996）。``stdout_encoding`` だけでは「cp932 だが
        # errors=replace なので落ちない」のか「落ちる」のかが区別できず、実機の ``▶`` クラッシュを run の
        # ログから同定できなかった。verdict の語彙は doctor の console セクションと同一。
        "console_encoding": _safe(_probe_console_encoding),
        "confinement": _safe(_conf),
        "stt": _safe(lambda: _probe_stt(language)),
        "systap": _safe(_probe_systap),
        "audio": _safe(_probe_audio_recording),
        "auth": _safe(_auth),
        "build": _safe(probe_build),
    }


def collect(language: str = "ja") -> dict[str, Any]:
    """全セクションを評価して 1 つの dict にまとめる（``--json`` の出力そのもの）。

    RunLog の環境スナップショットからも同じ関数を呼べるよう、CLI から独立させてある。
    """
    sections: dict[str, Any] = {
        "platform": _safe(_probe_platform),
        "wire_encoding": _safe(_probe_wire_encoding),
        "console_encoding": _safe(_probe_console_encoding),
        "confinement": _safe(_probe_confinement),
        "stt": _safe(lambda: _probe_stt(language)),
        "systap": _safe(lambda: _probe_systap(freshness=True)),
        "speech": _safe(_probe_speech),
        "audio": _safe(_probe_audio_recording),
        "office": _safe(_probe_office),
        "llm": _safe(_probe_llm),
        "settings": _safe(_probe_settings),
        "desktop_secret_access": _safe(probe_secret_access),
        "desktop_lifecycle": _safe(probe_lifecycle),
        "desktop_chat_attachments": _safe(probe_chat_attachments),
        "desktop_project_files": _safe(probe_project_files),
        "recent_degrade": _safe(_probe_recent_degrade),
        "recent_pack": _safe(_probe_recent_pack),
        "plugins": _safe(probe_plugins),
        "connectors": _safe(probe_connectors),
        "store_migration": _safe(store_migration.probe),
    }
    sections["spines"] = _safe(lambda: _predict_spines(sections))
    return sections


#: console verdict の人間向け説明（#1996）。語彙自体は ``console_encoding`` と共有し、
#: ここは「その 1 語が端末にとって何を意味するか」だけを足す。
_CONSOLE_VERDICT_LABELS = {
    "ok": "[green]ok[/]（そのまま出せる）",
    "degraded": "[yellow]degraded[/]（CP932 外の記号は ? に退避される・クラッシュしない）",
    "crash_risk": "[red]crash_risk[/]（CP932 外の記号で UnicodeEncodeError = プロセスが落ちる）",
}


#: desktop 転送互換の人間向け説明（#2026）。``verdict``（落ちないか）とは別の軸で、
#: 「desktop の strict UTF-8 decode を通れるか」だけを見る。
_TRANSPORT_LABELS = {
    "compatible": "[green]compatible[/]（stdout/stderr とも UTF-8・desktop が読める）",
    "incompatible": "[red]incompatible[/]（UTF-8 以外が混じる = desktop は invalid utf-8 sequence で失敗）",
}


def _console_rows(cons: dict[str, Any]) -> list[tuple[str, str]]:
    """console encoding セクションの行（#1996 / #2026）。

    2 つの軸を別々に出す。``総合`` は「プロセスが落ちないか」、``desktop 転送`` は
    「desktop が strict UTF-8 として読めるか」で、**前者が ok でも後者が incompatible なら
    desktop からは使えない**（#2026 の症状。クラッシュしないので verdict だけ見ると見逃す）。
    """
    rows = []
    for name in ("stdout", "stderr"):
        stream = cons.get(name) or {}
        rows.append((name, f"{stream.get('encoding')} errors={stream.get('errors')} → {stream.get('verdict')}"))
    rows.append(("frozen", str(cons.get("frozen"))))
    rows.append(("総合", _CONSOLE_VERDICT_LABELS.get(str(cons.get("verdict")), "[yellow]?[/]")))
    rows.append(("desktop 転送", _TRANSPORT_LABELS.get(str(cons.get("desktop_transport")), "[yellow]?[/]")))
    return rows


def _recent_degrade_rows(degrade: dict[str, Any]) -> list[tuple[str, str]]:
    """直近セッションの degrade セクションの行（#2023）。

    3 状態を区別する: 検知した degrade（``red``）/ 検知した「degrade 無し」（``green``）/
    セッションが無い等で判定できなかった「未検査」（``dim``。誤って「degrade 無し」と
    混同しない）。
    """
    if degrade.get("degraded"):
        mark = "[red]degraded[/]（前回セッションで launch が失敗し nicety を落とした）"
    elif degrade.get("checked"):
        mark = "[green]degrade 無し[/]"
    else:
        mark = f"[dim]未検査[/]（{degrade.get('note') or degrade.get('error') or '-'}）"
    rows = [("直近セッション", str(degrade.get("session") or "-")), ("worker_launch_degraded", mark)]
    if degrade.get("error"):
        rows.append(("error", str(degrade.get("error"))))
    return rows


def _recent_pack_rows(probe: dict[str, Any]) -> list[tuple[str, str]]:
    """直近の依存パックからの導入の行（#59）。run が無い「未検査」を成功と混同しない。"""
    from rich.markup import escape

    if not probe.get("checked"):
        return [("直近の run", f"[dim]未検査[/]（{escape(str(probe.get('note') or probe.get('error') or '-'))}）")]
    ok = probe.get("ok")
    mark = "[green]成功[/]" if ok else ("[red]失敗あり[/]" if ok is False else "[yellow]不明[/]（途中で終わった）")
    rows = [("直近の run", f"{probe.get('run_id')} → {mark}")]
    if probe.get("error"):
        rows.append(("error", f"[yellow]{escape(str(probe['error']))}[/]"))
        return rows
    rows.append(("フォルダ", f"{escape(str(probe.get('pack') or '-'))}（あった: {probe.get('pack_exists')}）"))
    for path in probe.get("missing_files") or []:
        rows.append(("無いモデル", escape(str(path))))
    for item in probe.get("asset_errors") or []:
        rows.append((f"失敗 {escape(str(item.get('asset')))}", escape(str(item.get("error")))))
    if probe.get("plugins_error"):
        rows.append(("plugins/ を読めない", f"[red]{escape(str(probe['plugins_error']))}[/]"))
    if probe.get("plugins_skipped"):
        names = "、".join(escape(str(name)) for name in probe["plugins_skipped"])
        rows.append(("plugins/ で飛ばした物", f"{names}（ファイルか、. で始まる名前なので plugin として入れていない）"))
    for item in probe.get("plugins") or []:
        name = f"plugin {escape(str(item.get('name')))}"
        if item.get("outcome") == "refused":
            detail = (
                f"[red]入れなかった[/] `{escape(str(item.get('detail_code')))}` "
                f"{escape(str(item.get('message') or ''))}"
            )
        else:
            previous = (
                f"（前の版 {escape(str(item.get('previous_version')))}）" if item.get("outcome") == "replaced" else ""
            )
            detail = f"{escape(str(item.get('outcome')))} {escape(str(item.get('version') or '-'))}{previous}"
        rows.append((name, detail))
    return rows


def _store_migration_rows(probe: dict[str, Any]) -> list[tuple[str, str]]:
    """旧配置の置き場に残っている物（#2502 / #3519）。残りが無ければ 1 行で「無し」と出す。"""
    from rich.markup import escape

    if probe.get("error"):
        return [("error", f"[yellow]{escape(str(probe['error']))}[/]")]
    pending = [p for p in probe.get("pending") or [] if isinstance(p, dict)]
    if not pending:
        return [("旧置き場", "[green]残り無し[/]")]
    return [
        (
            f"{item.get('store')} {item.get('name')}",
            f"[dim]{store_migration.FOREIGN}[/] {escape(str(item.get('from')))}（本体の物ではなく動かさない）"
            if item.get("reason") == store_migration.FOREIGN
            else f"[yellow]{item.get('reason')}[/] {escape(str(item.get('from')))} -> {escape(str(item.get('to')))}",
        )
        for item in pending
    ]


def _settings_rows(settings: dict[str, Any]) -> list[tuple[str, str]]:
    """settings セクションの行（#2097）。層ごとに 1 行、問題のある層だけ色を付ける。

    **無い層も「未作成」として出す**。「その層にファイルが無い」ことが答えになる相談
    （org 層に token を置いたつもりが project 層に居た等）が実際にあるので、行ごと消さない。
    """
    rows: list[tuple[str, str]] = [("現行スキーマ版", f"v{settings.get('current')}")]
    for row in settings.get("layers", []):
        if not isinstance(row, dict):
            continue
        path = row.get("path")
        if row.get("error"):
            state = f"[yellow]{row['error']}[/]"
        elif not row.get("exists"):
            state = "[dim]未作成[/]"
        elif row.get("too_new"):
            state = (
                f"[red]v{row.get('schema_version')} — この doggies（v{settings.get('current')}）より新しい。"
                "書き換えは拒否されます。doggies を更新してください[/]"
            )
        elif row.get("anomalies"):
            keys = ", ".join(str(a) for a in row["anomalies"])
            state = (
                f"[yellow]v{row.get('schema_version')} — 旧形式の key が残っています（{keys}）。"
                "古い doggies が書き戻した可能性があります[/]"
            )
        else:
            state = f"[green]v{row.get('schema_version')}[/]"
        rows.append((str(row.get("layer")), f"{state}\n[dim]{path}[/]"))
    return rows


def _freshness_rows(freshness: dict[str, Any] | None) -> list[tuple[str, str]]:
    """鮮度 1 行。stale は NG と作り直しの手順、判定不能・対象外は「最新」と見分けがつく語で出す（#1751）。"""
    if not freshness:
        return []
    state = freshness.get("state")
    if state == "fresh":
        return [("freshness", "[green]OK[/]")]
    if state == "stale":
        built = _fmt_ts(freshness.get("binary_mtime"))
        source = _fmt_ts(freshness.get("source_commit_ts"))
        rebuild = freshness.get("rebuild_cmd")
        return [("freshness", f"[red]NG[/] ソースより古い（バイナリ {built} < ソース {source}）→ `{rebuild}`")]
    label = "[yellow]判定不能[/]" if state == "unknown" else "[dim]対象外[/]"
    return [("freshness", f"{label} {freshness.get('reason') or ''}")]


def _fmt_ts(value: Any) -> str:
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M") if isinstance(value, (int, float)) else "?"


def _office_rows(office: dict[str, Any]) -> list[tuple[str, str]]:
    """資料化ツールセクションの行（#2051）。見つかれば**パスと出所**、無ければ**取得導線**を
    その行に書く（「無い」だけでは、`doctor` の出力を貼られた側が次の一手を言えない）。
    """
    rows: list[tuple[str, str]] = []
    for name, info in (office.get("tools") or {}).items():
        if info.get("found"):
            where = info.get("path") or "（shim は次の husky chat で置かれます）"
            # 出所の [ は rich のエスケープで書く。小文字始まりの [doggies-shim] 等は装飾タグとして食べられて消える。
            detail = f"[green]OK[/] {where} \\[{info.get('origin')}]"
            if info.get("renderer"):
                detail += f"\n[dim]{info['renderer']}[/]"
            # 見つかるのに描けない（rhodopsin の render。#2900）。「OK」と書くと失敗が消える。
            if (probe := info.get("render")) and probe.get("state") != "ok":
                detail = f"[red]{probe['state']}[/] {info.get('path')}\n[dim]{probe.get('detail')}[/]"
        else:
            reason = f"（{info['reason']}）" if info.get("reason") else ""
            detail = f"[red]NG[/] 見つかりません{reason} {info.get('hint') or ''}".rstrip()
        rows.append((name, detail))
    if legacy := office.get("legacy_shims"):
        rows.append(("旧い shim", f"[yellow]{'・'.join(legacy)}[/] 取り下げられずに残っています（#2946）"))
    rows.append(("grant 済み root", "\n".join(office.get("tool_roots") or []) or "[red]なし[/]"))
    rows.append(("置き場", str(office.get("dir") or "-")))
    # 観測地点を人間向けにも出す。**これが無いと「doctor は OK と言った」で誤診される。**
    rows.append(("観測地点", str(office.get("observed_from") or "-")))
    if office.get("note"):
        rows.append(("注意", f"[yellow]{office['note']}[/]"))
    if office.get("error"):
        rows.append(("error", str(office["error"])))
    return rows


def _render_human(report: dict[str, Any]) -> None:
    from rich.console import Console
    from rich.table import Table

    # **診断ツールは、診断対象の壊れ方で落ちてはならない。** cp932 の console では
    # 表に出てくる記号（U+2014 等）が encode できず UnicodeEncodeError で死ぬ（実測）。
    # encoding は変えない（変えると「cp932 である」という診断自体を隠すことになる）。
    # 置換に落とすのは errors だけなので、報告している事実と出力の整合は保たれる。
    with suppress(Exception):
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]

    console = Console(highlight=False)

    def mark(value: Any) -> str:
        if value is True:
            return "[green]OK[/]"
        if value is False:
            return "[red]NG[/]"
        return "[yellow]?[/]"

    def section(title: str, rows: list[tuple[str, str]]) -> None:
        table = Table(title=title, title_justify="left", show_header=False, box=None, pad_edge=False)
        table.add_column(style="dim", no_wrap=True)
        table.add_column(overflow="fold")
        for key, value in rows:
            table.add_row(key, value)
        console.print(table)
        console.print()

    plat = report.get("platform", {})
    section(
        "platform / encoding",
        [
            ("platform", f"{plat.get('platform')} {plat.get('machine')} ({plat.get('version')})"),
            ("python", f"{plat.get('python')} frozen={plat.get('frozen')}"),
            ("code page", f"ACP={plat.get('acp')} OEMCP={plat.get('oemcp')}"),
            ("locale encoding", str(plat.get("locale_preferred_encoding"))),
            ("stdout encoding", f"{plat.get('stdout_encoding')} (tty={plat.get('stdout_isatty')})"),
            ("PYTHONIOENCODING", f"{plat.get('pythonioencoding')} [{plat.get('pythonioencoding_origin')}]"),
            ("PYTHONUTF8", f"{plat.get('pythonutf8')} [{plat.get('pythonutf8_origin')}]"),
        ],
    )

    wire = report.get("wire_encoding", {})
    section(
        "wire encoding（実際に書いて確かめた）",
        [
            ("encoding", str(wire.get("encoding"))),
            ("日本語 → UTF-8 で読めるか", mark(wire.get("japanese", {}).get("utf8_decodable"))),
            ("CP932 外の文字を書けるか", mark(wire.get("non_cp932", {}).get("encodable"))),
            ("総合", mark(wire.get("ok"))),
        ],
    )

    section("console encoding（人間向け出力・Rich / print）", _console_rows(report.get("console_encoding", {})))

    conf = report.get("confinement", {})
    section(
        "confinement",
        [
            ("active", f"{conf.get('active')} ({conf.get('isolation_class')})"),
            ("one-shot run", mark(conf.get("one_shot_run"))),
            ("persistent launch", mark(conf.get("persistent_launch"))),
            ("confined now", str(conf.get("is_confined_now"))),
        ],
    )

    section("直近セッションの degrade（実行時イベント、#2023）", _recent_degrade_rows(report.get("recent_degrade", {})))

    section("依存パック（deps ensure --pack の直近の run、#59）", _recent_pack_rows(report.get("recent_pack", {})))

    stt = report.get("stt", {})
    rows = [(key, f"{info.get('state')} ({info.get('name')})") for key, info in stt.get("models", {}).items()]
    section("stt（会議後の文字起こしのモデル）", rows)

    sysinfo = report.get("systap", {})
    section(
        "systap（システム音声）",
        [
            ("available", mark(sysinfo.get("is_available"))),
            ("path", f"{sysinfo.get('path')} [{sysinfo.get('origin')}]"),
            ("exists", mark(sysinfo.get("exists"))),
            *_freshness_rows(sysinfo.get("freshness")),
        ],
    )
    speech = report.get("speech", {})
    section(
        "speech（ライブ文字起こし / macOS）",
        [
            ("path", str(speech.get("path") or "-")),
            ("exists", mark(speech.get("exists"))),
            *_freshness_rows(speech.get("freshness")),
        ],
    )

    office = report.get("office", {})
    section(
        f"資料化ツール（rhodopsin — {office.get('observed_from') or '?'} 側の観測）",
        _office_rows(office),
    )

    audio = report.get("audio", {})
    llm = report.get("llm", {})
    auth_bits = [name for name, present in llm.get("auth_env", {}).items() if present]
    if llm.get("credentials_file"):
        auth_bits.append("~/.claude/.credentials.json")
    if llm.get("keychain"):
        auth_bits.append("Keychain")
    section(
        "録音 / LLM",
        [
            ("local recording", f"{mark(audio.get('local_recording'))} {audio.get('note') or ''}"),
            ("claude CLI", str(llm.get("claude_cli") or "-")),
            ("auth", f"{mark(llm.get('auth_ok'))} {', '.join(auth_bits) or '無し'}"),
        ],
    )

    section("settings（設定ファイルの版）", _settings_rows(report.get("settings", {})))
    section(
        "desktop lifecycle / pane layout（保持ログ全instance）", lifecycle_rows(report.get("desktop_lifecycle", {}))
    )
    section("desktop Keychain access（最新プロセス）", secret_access_rows(report.get("desktop_secret_access", {})))
    section(
        "desktop chat attachments（取込・採用・除外、最新プロセス）",
        chat_attachment_rows(report.get("desktop_chat_attachments", {})),
    )
    section(
        "desktop project files（読込・保存、最新プロセス）", project_file_rows(report.get("desktop_project_files", {}))
    )
    section("plugins（plugin の宣言・版の検査。import はしない）", plugin_rows(report.get("plugins", {})))
    section("connectors（connector.json・版の検査。実行はしない）", connector_rows(report.get("connectors", {})))
    section(
        "置き場の移行（#2502 / #3519。旧配置に残っている物）", _store_migration_rows(report.get("store_migration", {}))
    )

    spine_table = Table(title="spine 到達可能性", title_justify="left", box=None, pad_edge=False)
    spine_table.add_column("spine", style="dim", no_wrap=True)
    spine_table.add_column("", no_wrap=True)
    spine_table.add_column("理由", overflow="fold")
    for name, info in report.get("spines", {}).items():
        if not isinstance(info, dict):
            continue
        spine_table.add_row(name, mark(info.get("reachable")), str(info.get("reason")))
    console.print(spine_table)


def run_doctor_env(*, json_output: bool = False, language: str = "ja") -> int:
    """``doggies doctor env`` の本体。到達不能な spine が 1 つでもあれば非 0 を返す。

    終了コードを立てるのは、検証スクリプトが ``doctor env`` を前段ゲートとして使えるように
    するため（人間向けの読み物であると同時に、CI / probe の判定材料でもある）。
    """
    # 測定は必ず**出力を触る前**に行う（下の防御で stdout をいじるため、順序が意味を持つ）。
    report = collect(language)

    if json_output:
        # JSON の契約は UTF-8 である。console の encoding が cp932 でも壊れた JSON を
        # 出さないよう、テキスト層を通さずバイトで直接書く。console が cp932 であるという
        # 事実は report の中に載っているので、ここで守っても診断は隠れない。
        payload = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
        sys.stdout.buffer.write(payload.encode("utf-8"))
        sys.stdout.buffer.flush()
    else:
        _render_human(report)

    spines = report.get("spines", {})
    unreachable = [
        name for name, info in spines.items() if isinstance(info, dict) and info.get("reachable") is not True
    ]
    return 1 if unreachable else 0
