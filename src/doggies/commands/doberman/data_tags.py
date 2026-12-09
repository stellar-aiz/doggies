"""``patrol --target data``: フォルダごとの札 ``2_Data/<フォルダ>/TAG.md`` と目次（#3501・Issue #90）。

tag はドッグタグ（迷子札）。``2_Data/`` の、ファイルを直接持つフォルダ 1 つごとに、宣言（``core/tags/generic.md`` の
``data``）の項目を書く（ファイル 1 件ごとの行・種類・まとめ・受領元・概要は持たない）。手順は 3 つの対象で共通
（``tags.py``）で、ここはデータに固有のことだけを持つ:

- 新しい札の機械の値: 名前はフォルダの名前、日付は名前の先頭の ``YYYYMMDD[_HHMM]``（無ければフォルダの更新時刻）。
  話題だけを LLM（stage ``doberman-tag-data-folder``）に聞く。資料はファイルの名前の一覧と、文字のファイル数件の先頭
- **管理用の値**は札に書かず ``.doggies/doberman/tag-state/{ID}.json`` に置く（``{"format", "type", "fingerprint",
  "files", "run_id"}``）。指紋は直下のファイルの名前とバイト数から作り（中身は読まない）、変わったときだけ書き直す
  （``run_id`` は書き直した実行）。中身が変わっても話題は聞き直さない（値のある項目は書き換えない）。どの ``TAG.md``
  にも無い ID のファイルは、``2_Data/`` を読み切れた実行でだけ消す
- 直置きのファイルは ``data_bury.py`` が先にフォルダへしまう。そのときファイル 1 件ずつに聞く値（種類・概要・短い
  名前、stage ``doberman-tag-data``）の呼び出し（``ask_file``）は、しまう先と名前を決めるためだけに使う
  （札には書かない）。スキャンした PDF と画像は、作った画像を依頼に載せる（``_ask_with_images``、#3560）

値は RunLog に残さない。LLM を呼ぶのは confined の子の中だけ（``patrol.run_patrol``）。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

from doggies.commands.doberman import excerpt, records, stages, tagging, tags
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.data_scan import DATA_RELDIR, DOBERMAN_RELDIR, File, Scan, _excerpt, scan
from doggies.commands.doberman.tagging import Failed
from doggies.domain.common.ports import ImageStageBackend, TurnImage, TurnResult
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.domain.doberman import data_index as paging
from doggies.domain.doberman import data_tag
from doggies.domain.doberman import tag as tag_rules
from doggies.domain.doberman.tag import TAG_NAME
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

STATE_RELDIR = DOBERMAN_RELDIR / "tag-state"
KIND = tags.Kind(
    kind=paging.TYPE,
    label="データのフォルダ",
    spec=stages.DOBERMAN_TAG_DATA_FOLDER,
    index_reldir=paging.RELDIR,
    title=paging.TITLE,
    intro=paging.INTRO,
    resolve=lambda: resolve,  # 呼ぶときに引く（テストが差し替える）
    event="data_folders",
)
INDEX_PATH = tags.index_path(KIND)
#: 画像つきの呼び出しの失敗のうち、画像なしで聞き直すもの（backend の失敗の ``reason``。持たない例外は ``None``）。
#: 認証・上限・接続・停止など画像と関係ない失敗は聞き直さない（#3560）。
IMAGE_RETRY_CAUSES = (None, "provider_error")
#: 接続・時間切れの例外の名前。backend は分類しきれない例外を素通しし（``_translate_response_error``）、依頼を渡す
#: ときの失敗は元の型を ``original_type`` に残した ``provider_error`` にする。commands は SDK を import しないので名前で
#: 見る（Claude の SDK の ``CLIConnectionError`` 系、Codex の SDK の接続の例外）。
UNRELATED_TO_IMAGES = frozenset({
    "TimeoutError", "ConnectionError", "BrokenPipeError", "ConnectionResetError", "ConnectionAbortedError",
    "ConnectionRefusedError", "CLIConnectionError", "CLINotFoundError", "TransportClosedError", "ServerBusyError",
    "RetryLimitExceededError",
})  # fmt: skip


def _may_refuse_images(exc: BaseException) -> bool:
    """画像つきの呼び出しの失敗が、画像を受け付けなかったためでありうるか。分類（``reason``）が画像と関係しうるもので、
    例外とその原因の連なりに接続・時間切れが無いときだけ（#3560）。"""
    if getattr(exc, "reason", None) not in IMAGE_RETRY_CAUSES:
        return False
    seen: BaseException | None = exc
    for _ in range(8):  # 原因の連なりは短い。循環に備えて打ち切る
        if seen is None:
            return True
        names = {type(seen).__name__, getattr(seen, "original_type", None)}
        if isinstance(seen, (TimeoutError, ConnectionError)) or names & UNRELATED_TO_IMAGES:
            return False
        seen = seen.__cause__ or seen.__context__
    return True


CONCURRENCY = 6  # digest にならう
#: ``TAG.md`` の frontmatter と前書きのために、本文の上限から差し引く大きさ。
HEAD_ROOM = 4_000


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------


async def _ask(project: Path, spec, backend_name: str, prompt: str, schema: dict, log: RunLog) -> TurnResult:  # noqa: ANN001
    return await tagging.ask(
        resolve, spec, schema, prompt, project=project, backend_name=backend_name, log=log, stage="patrol"
    )


async def _ask_with_images(
    project: Path, backend_name: str, prompts: tuple[str, Callable[[str], str]], images: tuple[TurnImage, ...],
    schema: dict, log: RunLog, path: str,
) -> tuple[TurnResult, str | None]:  # fmt: skip
    """画像つきでファイル 1 件を聞く（#3560）。``prompts`` は画像つきの依頼と、理由から名前だけの依頼を作る関数。

    画像を渡せない backend（``accepts_images`` が無い）には名前だけの依頼を渡し ``image_unsupported``。画像つきの
    呼び出しが画像と関係しうる失敗（``_may_refuse_images``）で終わったら、新しい backend で 1 回だけ名前だけで聞き
    直し ``image_rejected``（前の会話に画像が残らないように開き直す）。返すのは答えと、画像を落とした理由。
    画像を渡すので ``tagging.ask`` には収めず、ここで ``turn_metrics`` を残す（聞き直しは ``_ask`` が残す）。
    """
    prompt, plain = prompts
    spec = stages.DOBERMAN_TAG_DATA
    ctx = tagging.TagContext(schema=schema, cwd=project, spec=spec, backend_name=backend_name, resume_session_id=None)
    turn, dropped, detail = None, None, None
    async with resolve(spec, ctx=ctx, backend_name=backend_name) as be:
        if not getattr(be, "accepts_images", False):
            turn, dropped = await tagging.dispatch(be.turn(plain("image_unsupported"))), "image_unsupported"
        else:
            try:
                turn = await tagging.dispatch(cast(ImageStageBackend, be).turn(prompt, images))
            except Exception as exc:  # noqa: BLE001 -- 画像を受け付けない失敗の型は provider ごとに違う
                if not _may_refuse_images(exc):
                    raise
                detail = type(exc).__name__
    if turn is None:
        await log.event("data_tag_image_rejected", stage="patrol", level="warning", file=path, detail=detail)
        return await _ask(project, spec, backend_name, plain("image_rejected"), schema, log), "image_rejected"
    record_turn_metrics(log, stage="patrol", metrics=turn.metrics)
    return turn, dropped


async def _material(project: Path, path: str, log: RunLog) -> excerpt.Excerpt:
    found, fields = await asyncio.to_thread(_excerpt, project, path, "ask")
    await log.event("data_tag_excerpted", stage="patrol", **fields)
    return found


async def ask_file(
    project: Path, file: File, keys: tuple[str, ...], backend_name: str, gate: asyncio.Semaphore, log: RunLog
) -> dict:
    """ファイル 1 件の値（種類・概要、直置きなら短い名前）を聞く。失敗は ``failed`` として返す（中断だけは伝える）。

    スキャンした PDF と画像は画像を依頼に載せる（#3560）。``images`` は ``sent``（載せて答えを得た）・``dropped``
    （作ったが載せられず名前だけで聞いた）・``None``（画像を作っていない）。
    """
    result: dict = {
        "path": file.path, "digest": file.digest, "outcome": "answered", "reason": None, "excerpt": None,
        "images": None,
    }  # fmt: skip
    started = time.monotonic()
    try:
        async with gate:
            found = await _material(project, file.path, log)
            result["excerpt"] = found.problem
            result["basis"] = data_tag.basis_of(found.problem, found.truncated)
            form = excerpt.FORMAT_LABELS[found.format]
            prompt = data_tag.build_file_prompt(
                file.path, file.size, form, (found.text, found.truncated, found.problem), keys, len(found.images)
            )
            size = len(prompt.encode("utf-8"))
            if size > data_tag.MAX_INPUT_BYTES:
                raise Failed("too_large", input_bytes=size)
            await log.event(
                "data_tag_started", stage="patrol", file=file.path, input_bytes=size, definition_bytes=0,
                images=len(found.images), image_bytes=sum(map(len, found.images)),
            )  # fmt: skip
            schema = data_tag.file_schema(keys)
            if found.images:

                def plain(reason: str) -> str:
                    return data_tag.build_file_prompt(file.path, file.size, form, ("", False, reason), keys)

                images = tuple(TurnImage(excerpt.IMAGE_MEDIA_TYPE, data) for data in found.images)
                turn, dropped = await tagging.call(
                    _ask_with_images(project, backend_name, (prompt, plain), images, schema, log, file.path)
                )
                result["images"] = "dropped" if dropped else "sent"
                if dropped:
                    result["excerpt"], result["basis"] = dropped, data_tag.basis_of(dropped, False)
            else:
                turn = await tagging.call(_ask(project, stages.DOBERMAN_TAG_DATA, backend_name, prompt, schema, log))
            values, keyword = data_tag.check_file_output(tagging.structured(turn), keys)
            if values is None:
                raise Failed("invalid_output", detail=keyword)
    except Failed as failure:
        if isinstance(failure, tagging.Deferred):
            return result | {"outcome": "deferred", "reason": failure.reason, "detail": failure.stop_reason}
        await log.event(
            "data_tag_failed", stage="patrol", level="error", file=file.path, reason=failure.reason, **failure.fields
        )
        return result | {"outcome": "failed", "reason": failure.reason, "detail": failure.fields.get("detail")}
    await log.event(
        "data_tagged",
        stage="patrol",
        file=file.path,
        mode="file",
        reason=None,
        asked=list(keys),
        inherited=[],
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return result | {"values": values}


async def ask_files(project: Path, jobs: list[tuple[File, tuple[str, ...]]], backend_name: str, log: RunLog):
    gate = asyncio.Semaphore(CONCURRENCY)
    calls = [asyncio.create_task(ask_file(project, file, keys, backend_name, gate, log)) for file, keys in jobs]
    return await tagging.settle(calls, [file.path for file, _ in jobs], log, failed_event="data_tag_failed")


# ---------------------------------------------------------------------------
# フォルダの札
# ---------------------------------------------------------------------------


def units(project: Path, found: Scan) -> tags.Found:
    """フォルダの札の状態（パス順）。読めない ``TAG.md`` は ``unreadable``。"""
    root = project / DATA_RELDIR
    out: list[tags.Unit] = []
    unreadable: list[dict] = []
    for folder in found.folders:
        location = f"{DATA_RELDIR.as_posix()}/{folder.path}"
        if folder.problem:
            unreadable.append({"path": location, "reason": folder.problem})
            continue
        name = folder.path.rstrip("/").rsplit("/", 1)[-1]
        machine: dict = {}
        if folder.data is None:
            try:
                mtime = os.stat(root / folder.path).st_mtime_ns
            except OSError:
                unreadable.append({"path": location, "reason": "unreadable"})
                continue
            machine = {"name": tag_rules.one_line(name, 200), "date": tag_rules.date_from_name(name)
                       or tag_rules.date_from_mtime(mtime)}  # fmt: skip
        names = [file.name for file in folder.files]

        def material(directory: Path = root / folder.path, names: list[str] = names, name: str = name) -> str:
            return f"フォルダ: {name}\n\n" + tags.folder_material(directory, names)

        out.append(tags.read_unit(KIND, location, location.rstrip("/"), TAG_NAME, folder.data, machine, material))
    return tags.Found(out, unreadable)


def needs_llm(project: Path, limit: int, *, loose: bool = True) -> bool:
    """LLM を呼ぶ（= confined で再実行する）か。中身は読まない。``loose`` は直置きのファイルも数えるか。"""
    if limit <= 0 or not (project / DATA_RELDIR).is_dir():
        return False
    found = scan(project)
    # stellar:debt(perf) 移せない（パスが長すぎる）直置きだけでも子を起こす。upgrade: data_bury の判定をここで使う
    if loose and found.loose:
        return True
    return bool(units(project, found).pending)


def _fingerprint(files: tuple[File, ...]) -> str:
    """直下のファイルの名前とバイト数の指紋（並び順によらない。中身は読まない）。"""
    return data_tag.contents_mark([(file.name, str(file.size)) for file in files])


def _state_failed(log: RunLog, action: str, exc: BaseException, tag_id: str | None = None) -> None:
    log.event_sync(
        "data_folders_state_failed",
        stage="patrol",
        level="warning",
        action=action,
        id=tag_id,
        reason=type(exc).__name__,
    )


def write_states(project: Path, found: Scan, settled: tags.Found, log: RunLog) -> dict[str, int]:
    """目次に載るフォルダの管理用の値を書き、どの札にも無い ID のファイルを消す（読み切れた実行だけ）。"""
    by_location = {f"{DATA_RELDIR.as_posix()}/{folder.path}": folder for folder in found.folders}
    live: set[str] = set()
    written = 0
    for row in tags.rows_of(settled):
        live.add(row.id)
        folder = by_location.get(row.location)
        if folder is None:
            continue
        value = {"format": 1, "type": KIND.kind, "fingerprint": _fingerprint(folder.files), "files": len(folder.files)}
        name = f"{row.id}.json"
        try:
            before = records.read_document(project, STATE_RELDIR, name)
            if before is not None and {key: before.get(key) for key in value} == value:
                continue
            records.publish_document(project, STATE_RELDIR, name, value | {"run_id": log.run_id})
        except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
            _state_failed(log, "write", exc, row.id)
            continue
        written += 1
        log.event_sync("data_folders_state_written", stage="patrol", file=row.location, id=row.id, files=value["files"])
    removed = 0
    if found.complete and not settled.unreadable and (project / STATE_RELDIR).is_dir():
        known = live | {unit.tag.id for unit in settled.units if unit.tag.id}
        try:
            with pinned_directory(project, STATE_RELDIR) as (directory, dir_fd):
                for entry in sorted(os.listdir(directory)):
                    if not entry.endswith(".json") or entry.removesuffix(".json") in known:
                        continue
                    if not entry.startswith(f"{KIND.kind}_"):
                        continue
                    records.unlink(directory, dir_fd, entry)
                    removed += 1
                    log.event_sync("data_folders_state_removed", stage="patrol", id=entry.removesuffix(".json"))
        except (OSError, SessionLockError, records.JournalError) as exc:
            _state_failed(log, "remove", exc)
    return {"state_written": written, "state_removed": removed}


def regenerate_index(project: Path, log: RunLog, *, reissue: bool = True) -> dict:
    """フォルダを走査し直して目次を作り直し、管理用の値を揃える。"""
    found = scan(project)
    settled = units(project, found)
    index = tags.write_index(project, KIND, settled, log, reissue=reissue)
    if index["outcome"] in tags.FAILED:
        return index
    return index | write_states(project, found, units(project, scan(project)) if index["reissued"] else settled, log)


def patrol_data(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    dry_run: bool = False,
    steps: frozenset[str] = frozenset({"bury", "tag"}),
) -> dict:
    """``patrol --target data`` の段: フォルダ構成 → 直置きのファイルをしまう → 札 → 目次（#3501）。

    ``dry_run`` なら中身も読まず何も書かない。札は ``limit`` 件まで（直置きのファイルに聞いた回数を差し引く）、
    しまう先の判断は ``judge_limit`` 件まで（#3433）。``2_Data/MAINTENANCE.md``（#3393）は段の最初に読み、拒否されたら
    何もしない（``tag.outcome`` は ``maintenance_rejected``、終了コード 1）。

    ``steps`` は行う段（#3399）。``bury``（``data_bury.bury_data``）は直置きのファイルを ``MAINTENANCE.md`` のフォルダ、
    残りを ``{YYYYMMDD}_{短い名前}/`` へ移す。直置きのファイルについて LLM に聞くのは ``tag`` も行う実行だけ。
    """
    from doggies.commands.doberman import data_bury  # data_bury が data_tags を読み込むので、ここで読み込む

    index: dict = {"path": INDEX_PATH}
    summary: dict = {}
    layout = layouts.load(project, "data", log)
    if layout.outcome != "absent":
        summary["maintenance"] = layout.summary()
    if layout.rejection is not None:
        skipped = {"outcome": "skipped", "reason": "maintenance_rejected", "listed": 0}
        return summary | {"tag": tags.idle("maintenance_rejected", limit, None), "index": index | skipped}
    if not (project / DATA_RELDIR).is_dir():
        missing = {"outcome": "data_dir_missing", "reason": None, "listed": 0}
        if not dry_run and (project / INDEX_PATH).is_file():
            missing = regenerate_index(project, log, reissue=False)
        else:
            log.event_sync("data_index_written", stage="patrol", outcome="data_dir_missing", listed=0)
        return summary | {"tag": tags.idle("data_dir_missing", limit, None), "index": index | missing}
    result: dict = dict(summary)
    loose: dict = {"known": {}, "asked": []}
    if "bury" in steps:
        result["bury"], loose = data_bury.bury_data(
            project, log, layout.maintenance, limit=limit if "tag" in steps else 0, judge_limit=judge_limit,
            backend_name=backend_name, dry_run=dry_run,
        )  # fmt: skip
    if dry_run:
        if "tag" in steps:
            settled = units(project, scan(project, log))
            tags.log_found(KIND, settled, log)
            result["tag"] = tags.idle("dry_run", limit, settled)
        return result | {"index": index | {"outcome": "dry_run", "reason": None}}
    if "tag" in steps:
        settled = units(project, scan(project, log))
        tags.log_found(KIND, settled, log)
        asked = loose["asked"]
        tag = tags.tag_units(project, KIND, settled, log, limit=max(0, limit - len(asked)), backend_name=backend_name)
        failed = sum(item["outcome"] == "failed" for item in asked)
        if failed:
            log.mark_failed("data_tag_failed", count=failed)
        tag |= {"limit": limit, "files_asked": len(asked), "files_failed": failed}
        tag["failed"] += failed
        result["tag"] = tag
    return result | {"index": index | regenerate_index(project, log, reissue="tag" in steps)}


def _why(reason: str | None) -> str:
    return data_tag.UNREAD_REASONS.get(reason or "") or tags.why(reason)
