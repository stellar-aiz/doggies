"""``doggies deps ensure --pack <フォルダ>`` — 依存パックから、ネットにつながずに依存を入れる（#55・#59）。

依存パックは配布者が ``scripts/build_deps_pack.py`` で作るフォルダで、``models/<モデルのファイル名>`` と
``plugins/<name>/`` を持つ。ここが導入の持ち主で、RunLog を開き、文字起こしのモデルのアセット
（``commands/shepherd/setup.model_asset``）と plugin のアセット（:func:`plugin_asset`）を集めて、
``run_setup`` に順に揃えさせる。進捗の JSONL と表示は ``run_setup`` が流す。

どの犬のものでもない操作で、project にも属さないので、RunLog は home の下
（``~/.doggies/logs/deps/<日時>-pack/``）に置く。``doggies doctor env`` の「依存パック」の節が直近の run を読む。
イベントの語彙は共有の診断の手引き（``core/doctor/shared/deps-pack.md``）。
"""

from __future__ import annotations

import os
from pathlib import Path

from doggies.commands import plugin as plugin_cmd
from doggies.commands.shepherd import setup as shepherd_setup
from doggies.services.runlog import RunLog

#: RunLog の ``dog`` と ``run_kind``。``doctor env`` の ``_probe_recent_pack`` が同じ名前で探す。
RUNLOG_DOG = "deps"
RUNLOG_KIND = "pack"


def plugin_asset(src: Path, pack: Path, runlog: RunLog) -> shepherd_setup.Asset:
    """依存パックの ``plugins/<name>/`` 1 つのアセット（#59）。名前は ``plugin:<name>@<version>``（版が読めなければ
    ``plugin:<name>``）。desktop は ``plugin:`` の名前から、入れた plugin の名前と版を出す。

    判定・写し・入れ替えは ``commands/plugin.install_from_pack``（``plugin add`` と同じ判定）が持ち、ここは
    結果を RunLog の ``setup_pack_plugin_installed`` / ``setup_pack_plugin_refused`` に残すだけ。同じ中身の
    ``pack`` が既に入っていて、``fetch`` なら断らない物（``plugin_cmd.pack_plugin_ready``）は写さない
    （``is_ready``）。写さなかったことも ``outcome="unchanged"`` で残す（``_run_assets`` は揃っているアセットに
    イベントを出さないので、残さないと ``doctor env`` から入れ直しの結果が見えない）。
    結果は 1 つの plugin に 1 度だけ残す（``is_ready`` を何度呼ばれても、入れた後に呼ばれても重ねない）。
    """
    from doggies.services.plugin_store import PluginError

    version = plugin_cmd.pack_plugin_version(src)
    name = f"plugin:{src.name}" + (f"@{version}" if version else "")
    recorded = False

    def fetch() -> None:
        nonlocal recorded
        recorded = True
        try:
            entry, previous = plugin_cmd.install_from_pack(src, pack)
        except PluginError as exc:
            runlog.event_sync(
                "setup_pack_plugin_refused",
                stage="setup",
                level="error",
                name=src.name,
                path=str(src),
                version=version,
                detail_code=exc.detail_code,
                phase=exc.phase,
                message=exc.message,
                errors=exc.errors,
            )
            raise RuntimeError(f"{exc.message}（{exc.detail_code}）") from exc
        runlog.event_sync(
            "setup_pack_plugin_installed",
            stage="setup",
            name=entry.name,
            path=str(src),
            version=entry.version,
            outcome="replaced" if previous is not None else "installed",
            previous_version=previous.version if previous is not None else None,
            dest=str(entry.path),
            kind=entry.kind,
            files=(entry.pack or {}).get("files"),
        )

    def is_ready() -> bool:
        nonlocal recorded
        if not plugin_cmd.pack_plugin_ready(src):
            return False
        if recorded:
            return True
        recorded = True
        runlog.event_sync(
            "setup_pack_plugin_installed",
            stage="setup",
            name=src.name,
            path=str(src),
            version=version,
            outcome="unchanged",
            previous_version=version,
            kind="pack",
            files=0,
        )
        return True

    return shepherd_setup.Asset(name=name, is_ready=is_ready, fetch=fetch)


def _unreadable_plugins_asset(error: str) -> shepherd_setup.Asset:
    """``plugins/`` を読めなかったことを、失敗するアセット ``plugins`` として流す。

    ほかの失敗と同じ語彙（``setup_pack_asset_download_failed``・``summary.json`` の ``failed_assets``）に乗せるので、
    desktop の表示と ``doctor env`` が同じ読み方で理由を出せる。
    """

    def fetch() -> None:
        raise RuntimeError(f"依存パックの {plugin_cmd.PACK_PLUGINS_DIR}/ を読めません: {error}")

    return shepherd_setup.Asset(name=plugin_cmd.PACK_PLUGINS_DIR, is_ready=lambda: False, fetch=fetch)


def run_pack(pack: Path, *, json_output: bool = False) -> int:
    """依存パック ``pack`` からモデルと plugin を入れる。1 つでも失敗すれば非 0。

    利用者が場所を選ぶ操作なので、どのフォルダの、どのファイルを、照合した結果どうなったかを RunLog に残す。
    モデルのファイルが無くてもダウンロードへ切り替えない（黙って通信しない）。
    """
    pack = Path(os.path.abspath(pack))
    keys = shepherd_setup.resolve_model_keys()
    with RunLog(cwd=Path.home(), local_only=True, dog=RUNLOG_DOG, run_kind=RUNLOG_KIND) as runlog:
        # ``plugins/`` を読めなくても、RunLog と ``setup_completed`` を残してから失敗で終わる（モデルは入れる）。
        plugins_error: str | None = None
        try:
            plugin_dirs, plugins_skipped = plugin_cmd.pack_plugin_dirs(pack)
        except OSError as exc:
            plugin_dirs, plugins_skipped, plugins_error = [], [], f"{type(exc).__name__}: {exc}"
        runlog.event_sync(
            "setup_pack_started",
            stage="setup",
            pack=str(pack),
            pack_exists=pack.is_dir(),
            files=[
                {
                    "key": key,
                    "path": str(shepherd_setup.pack_model_path(pack, key)),
                    "exists": shepherd_setup.pack_model_path(pack, key).is_file(),
                }
                for key in keys
            ],
            plugins=[{"name": src.name, "path": str(src), "is_dir": src.is_dir()} for src in plugin_dirs],
            plugins_skipped=plugins_skipped,
            plugins_error=plugins_error,
        )
        runlog.write_summary(pack=str(pack))
        assets = [shepherd_setup.model_asset(key, pack) for key in keys]
        assets += [plugin_asset(src, pack, runlog) for src in plugin_dirs]
        if plugins_error is not None:
            assets.append(_unreadable_plugins_asset(plugins_error))
        code = shepherd_setup.run_setup(json_output=json_output, assets=assets, runlog=runlog, from_pack=True)
        if code:
            runlog.mark_failed("setup_pack_failed")
    return code
