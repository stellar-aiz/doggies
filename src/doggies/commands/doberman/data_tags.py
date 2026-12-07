"""``patrol --target data``: フォルダごとのタグ ``2_Data/<フォルダ>/TAG.md`` と目次 ``.doggies/index/data/``（#3501）。

tag はドッグタグ（迷子札）。``2_Data/`` の、ファイルを直接持つフォルダ 1 つごとに ``TAG.md`` を付ける（規則は
``domain/doberman/data_tag.py``、走査と中身の印は ``data_scan.py``、目次は ``data_index.py``）。直置きのファイルは
``data_bury.py`` が先にフォルダへ移す。

開けないまま落ち着いたフォルダは、実行のたびに読み直してみて、読めたら作り直す。以前の値（format 1 の ``TAG.md`` の
行・以前のメタデータ）から作る行は、LLM に聞かず抜粋だけを作り直して根拠を決める（読む量の上限に数える）。
種類ごとのまとめにするフォルダ（``grouped``）は中身を読まない。

LLM に聞くのは、ツールを持たない stage だけ。ファイル 1 件につき 1 回（``doberman-tag-data``。種類・概要）は、
``TAG.md`` に名前と印の合う行が無く、以前のメタデータ（``.doggies/doberman/data-tags/<sha256>.md``）にも当たらない
ファイルだけ。フォルダにつき 1 回（``doberman-tag-data-folder``。概要・話題と案件の項目）は、中身の指紋が変わった・
``TAG.md`` が無い・案件の項目が欠けたフォルダで、ファイルを読まず、本文の行だけを資料にする。``--limit`` は両方を
合わせた呼び出しの数。上限に当たったフォルダは揃った行までを書き（``contents`` は空）、次の実行が続きを聞く。
スキャンした PDF と画像は、作った画像を依頼に載せる（``_ask_with_images``、#3560）。画像を渡す前に名前だけで書いた
行は、今の行を残したまま 1 回だけ聞き直す（``data_scan.image_retry``。``--limit`` に数える）。

件数で ``grouped`` になるフォルダは束を決め（規則は ``data_tag.bundles``、#3503）、``.eml``・``.msg`` はヘッダ部
だけを読む（``excerpt.mail_headers``。``.msg`` は元のメールのヘッダ、#3526。読む量の上限には数えない）。束 1 つに
つき 1 回（``doberman-tag-data-bundle``。説明だけ）は、``TAG.md`` に印の合う束の行が無い束だけ。フォルダの
呼び出しは束の説明が揃ってから行い、束と拡張子の行の顔ぶれ（``groups``）が変わったときだけ概要・話題を聞き直す。
``--limit`` は 3 種を合わせた呼び出しの数。
値は RunLog に残さない。LLM を呼ぶのは confined の子の中だけ（``patrol.run_patrol``）。

読めない ``TAG.md`` は ``.doggies/doberman/data-tag-backups/`` へ退避してから作り直す。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Any, ClassVar, cast

from doggies.commands.doberman import definitions, excerpt, records, stages, tagging
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.data_scan import (
    DATA_RELDIR,
    DOBERMAN_RELDIR,
    PENDING,
    Examiner,
    File,
    Folder,
    Scan,
    _excerpt,
    _pending_count,
    counts,
    basis_counts,
    image_retry,
    read_legacy,
    scan,
    write_cache,
)
from doggies.commands.doberman.tagging import Failed
from doggies.domain.common.ports import ImageStageBackend, TurnImage, TurnResult
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.domain.doberman import data_tag, project_fields
from doggies.domain.doberman.data_tag import TAG_NAME, Meta, Row, Tag
from doggies.domain.doberman.definition import Definition, Field
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

TAG_BACKUP_RELDIR = DOBERMAN_RELDIR / "data-tag-backups"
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
        if tagging.manual_data_deferred(failure):
            return result | {"outcome": "deferred", "reason": failure.reason}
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


async def _ask_folder(
    project: Path, plan: _Plan, topics: list[str], backend_name: str, gate: asyncio.Semaphore, log: RunLog,
    definition: Definition | None,
) -> dict:  # fmt: skip
    """フォルダの値（概要・話題と案件の項目）を聞く。資料は本文の行だけで、ファイルを読まない。"""
    fields = definition.fields if definition else ()
    result: dict = {"path": plan.folder.path, "outcome": "answered", "reason": None}
    try:
        async with gate:
            prompt = data_tag.build_folder_prompt(
                f"{DATA_RELDIR.as_posix()}/{plan.folder.path}", plan.entries.material(), topics, plan.keys, definition
            )
            section = len(project_fields.prompt_section(definition).encode("utf-8"))
            await log.event(
                "data_folder_tag_started",
                stage="patrol",
                folder=plan.folder.path,
                input_bytes=len(prompt.encode("utf-8")) - section,
                definition_bytes=section,
            )
            schema = data_tag.folder_schema(plan.keys, fields)
            turn = await tagging.call(_ask(project, stages.DOBERMAN_TAG_DATA_FOLDER, backend_name, prompt, schema, log))
            values, keyword = data_tag.check_folder_output(tagging.structured(turn), plan.keys, fields)
            if values is None:
                raise Failed("invalid_output", detail=keyword)
    except Failed as failure:
        if tagging.manual_data_deferred(failure):
            return result | {"outcome": "deferred", "reason": failure.reason}
        await log.event(
            "data_folder_tag_failed",
            stage="patrol",
            level="error",
            folder=plan.folder.path,
            reason=failure.reason,
            **failure.fields,
        )
        return result | {"outcome": "failed", "reason": failure.reason, "detail": failure.fields.get("detail")}
    return result | {"values": values}


async def _ask_folders(project: Path, plans: list[_Plan], topics: list[str], backend: str, log: RunLog, definition):  # noqa: ANN001
    gate = asyncio.Semaphore(CONCURRENCY)
    calls = [asyncio.create_task(_ask_folder(project, p, topics, backend, gate, log, definition)) for p in plans]
    paths = [plan.folder.path for plan in plans]
    return await tagging.settle(calls, paths, log, failed_event="data_folder_tag_failed")


async def _ask_bundle(
    project: Path, folder: str, bundle: data_tag.Bundle, backend_name: str, gate: asyncio.Semaphore, log: RunLog
) -> dict:
    """束 1 つの説明を聞く。資料は機械が決めた件数・期間・名前と件名の例だけ（#3503）。"""
    result: dict = {"path": _bundle_key(folder, bundle), "outcome": "answered", "reason": None}
    try:
        async with gate:
            prompt = data_tag.build_bundle_prompt(f"{DATA_RELDIR.as_posix()}/{folder}", bundle)
            await log.event(
                "data_bundle_tag_started",
                stage="patrol",
                folder=folder,
                bundle=bundle.mark,
                rule=bundle.rule,
                input_bytes=len(prompt.encode("utf-8")),
            )
            schema = data_tag.bundle_schema()
            turn = await tagging.call(_ask(project, stages.DOBERMAN_TAG_DATA_BUNDLE, backend_name, prompt, schema, log))
            values, keyword = data_tag.check_bundle_output(tagging.structured(turn))
            if values is None:
                raise Failed("invalid_output", detail=keyword)
    except Failed as failure:
        if tagging.manual_data_deferred(failure):
            return result | {"outcome": "deferred", "reason": failure.reason}
        await log.event(
            "data_bundle_tag_failed", stage="patrol", level="error", folder=folder, bundle=bundle.mark,
            reason=failure.reason, **failure.fields,
        )  # fmt: skip
        return result | {"outcome": "failed", "reason": failure.reason, "detail": failure.fields.get("detail")}
    return result | {"values": values}


async def _ask_bundles(project: Path, groups: list[_Grouped], backend_name: str, log: RunLog) -> list[dict]:
    gate = asyncio.Semaphore(CONCURRENCY)
    jobs = [(entries.folder.path, bundle) for entries in groups for bundle in entries.queue.jobs]
    calls = [asyncio.create_task(_ask_bundle(project, f, b, backend_name, gate, log)) for f, b in jobs]
    keys = [_bundle_key(folder, bundle) for folder, bundle in jobs]
    return await tagging.settle(calls, keys, log, failed_event="data_bundle_tag_failed")


def _bundle_key(folder: str, bundle: data_tag.Bundle) -> str:
    """束の呼び出しの名前（同じ実行で聞き直さないための鍵、``tagging.untried``）。"""
    return f"{folder}#{bundle.mark}"


# ---------------------------------------------------------------------------
# フォルダのタグ
# ---------------------------------------------------------------------------


@dataclass
class _Queue[T]:
    """LLM に聞くもの（``jobs``）と、今回は聞かない・聞けなかった数（``waiting``）。"""

    jobs: list[T] = field(default_factory=list)
    waiting: int = 0

    @property
    def done(self) -> bool:
        return not (self.jobs or self.waiting)

    def untried(self, kind: str, key: Callable[[T], str]) -> None:
        """同じ実行で聞いたものは聞き直さない（``tagging.untried``）。"""
        asking = tagging.untried(self.jobs, kind, key)
        self.waiting += len(self.jobs) - len(asking)
        self.jobs[:] = asking

    def cut(self, budget: int) -> int:
        """呼び出しの残り ``budget`` 回で切り、超えた分は待ちに数える。使った回数を返す。"""
        self.waiting += max(0, len(self.jobs) - budget)
        del self.jobs[max(0, budget) :]
        return len(self.jobs)

    def settle(self, answers: dict[str, dict], key: Callable[[T], str]) -> list[tuple[T, dict]]:
        """答えのあったものと答え。答えが欠けたものは待ちに数える。"""
        found = [(job, item) for job in self.jobs if (item := answers.get(key(job))) is not None]
        self.waiting += len(self.jobs) - len(found)
        self.jobs = []
        return found


@dataclass
class _Lines:
    """1 件 1 行の本文の段取り。"""

    folder: Folder
    kept: dict[str, str] = field(default_factory=dict)  # 名前 → 引き継ぐ行
    rows: dict[str, Row] = field(default_factory=dict)  # 名前 → 新しい行
    queue: _Queue[File] = field(default_factory=_Queue)  # LLM に聞くファイル
    reused: list[str] = field(default_factory=list)  # 以前のメタデータから行を作ったファイル
    retried: list[str] = field(default_factory=list)  # 画像を渡す前に名前だけで書いた行を聞き直すファイル（#3560）
    listing: ClassVar[str] = "lines"

    @staticmethod
    def key(file: File) -> str:
        return file.path

    def take(self, answers: dict[str, dict], explained: dict[str, dict]) -> None:  # noqa: ARG002
        """ファイルの呼び出しの答え（``ask_file`` の結果）を行にする。"""
        for file, item in self.queue.settle(answers, self.key):
            self.rows[file.name] = _row(file, item["values"], item["basis"], item["excerpt"])

    def derive(self, file: File, values: dict, examiner: Examiner) -> bool:
        """以前の値（種類・概要）に、抜粋だけを作り直して決めた根拠を付けて行にする。上限に当たったら False。"""
        if (found := examiner.basis_excerpt(file)) is None:
            return False
        self.rows[file.name] = _row(file, values, data_tag.basis_of(found.problem, found.truncated), found.problem)
        return True

    def keep(self, file: File, line: str) -> None:
        """行を引き継ぐ。画像を渡す前に名前だけで書いた行は、今の行を残したまま 1 回だけ聞き直す（#3560）。"""
        self.kept[file.name] = line
        if image_retry(file.name, line):
            self.queue.jobs.append(file)
            self.retried.append(file.path)

    def place(
        self, file: File, tag: Tag | None, legacy: dict[str, Meta], known: dict[str, dict], examiner: Examiner,
        log: RunLog,
    ) -> Meta | None:  # fmt: skip
        """1 件の行を決める（引き継ぐ・以前の値に根拠を足す・LLM に聞く）。以前のメタデータを使ったら、その値。"""
        digest = file.digest or ""
        line = tag.row(file.name, digest) if tag is not None else None  # 名前を詰めた行は名前だけを直す（#3534）
        if (
            line is not None
            and tag is not None
            and tag.values["format"] == data_tag.FORMAT
            and data_tag.row_basis(line)
        ):
            self.keep(file, line)
        elif line is not None:  # 根拠の列が無い行: 種類・概要（利用者が直した値も）を引き継ぎ、根拠だけを足す
            kind, summary = data_tag.row_values(line)
            if not self.derive(file, {"kind": kind, "summary": summary}, examiner):
                self.kept[file.name] = line  # 根拠の無いまま残し、次の実行で足す（Tag.bare）
        elif (meta := legacy.get(digest)) is not None:
            if not self.derive(file, meta.values, examiner):
                self.queue.waiting += 1
                return None
            self.reused.append(file.path)
            if digest not in known:  # この実行で移した直置きのファイルは、data_bury が残している（#3512）
                log.event_sync("data_tag_reused", stage="patrol", file=file.path, source="legacy")
            return meta
        elif (values := known.get(digest)) is None:
            self.queue.jobs.append(file)
        elif "basis" in values:
            self.rows[file.name] = _row(file, values, values["basis"], values.get("excerpt"))
        elif not self.derive(file, values, examiner):
            self.queue.waiting += 1
        return None

    def body(self) -> list[str]:
        files = self.folder.files
        unopened = {f.name: Row(f.name, None, None, "", "unopened", f.problem) for f in files if f.problem}
        lines = self.kept | {name: row.render() for name, row in (self.rows | unopened).items()}
        return [lines[name] for name in sorted(lines)]

    def basis(self) -> list[str]:
        """本文に載る行（``body`` と同じ集合）の根拠。聞き直して答えた行は、引き継いだ行より新しい行を数える。"""
        kept = [data_tag.row_basis(line) for name, line in self.kept.items() if name not in self.rows]
        return [basis for basis in kept if basis] + [row.basis for row in self.rows.values()]

    def material(self) -> list[str]:
        return self.body()

    def mark(self) -> str | None:
        return self.folder.lines_mark()

    def groups(self) -> str | None:
        return None

    def stats(self) -> dict[str, int]:
        """``data_folder_tagged`` の件数。"""
        rows = {"rows_kept": len(self.kept), "rows_new": len(self.rows) - len(self.reused)}
        rows |= {"rows_reused": len(self.reused), "waiting": self.queue.waiting}
        return rows | {"bundles": 0, "bundles_asked": 0, "bundles_waiting": 0}


@dataclass
class _Grouped:
    """束と拡張子ごとのまとめの本文の段取り（#3503）。束の無いまとめも含む。

    ``replaced`` は、本文が大きすぎて 1 件 1 行から落としたときの元の段取り（束は決めない。件数のログはその値）。
    """

    folder: Folder
    rest: list[str]  # 束に入らず拡張子ごとのまとめに載せる名前
    bundles: list[data_tag.Bundle] = field(default_factory=list)
    described: dict[str, str] = field(default_factory=dict)  # 束の印 → 引き継ぐ行
    queue: _Queue[data_tag.Bundle] = field(default_factory=_Queue)  # 説明を聞く束
    explained: dict[str, str | None] = field(default_factory=dict)  # 束の印 → この実行で聞いた説明
    replaced: _Lines | None = None
    listing: ClassVar[str] = "grouped"

    def key(self, bundle: data_tag.Bundle) -> str:
        return _bundle_key(self.folder.path, bundle)

    def take(self, answers: dict[str, dict], explained: dict[str, dict]) -> None:  # noqa: ARG002
        """束の呼び出しの答え（``_ask_bundle`` の結果）を説明にする。"""
        for bundle, item in self.queue.settle(explained, self.key):
            self.explained[bundle.mark] = item["values"]["summary"]

    def body(self) -> list[str]:
        bundles = [
            self.described.get(b.mark)
            or data_tag.bundle_line(b, self.explained.get(b.mark), answered=b.mark in self.explained)
            for b in self.bundles
        ]
        unopened = {file.name: "unopened" for file in self.folder.files if file.problem}
        return [*bundles, *data_tag.grouped_lines(self.rest, unopened)]

    def basis(self) -> list[str]:
        """まとめのフォルダは中身を読まないので、開けなかったもの以外は ``name_only``。"""
        return ["name_only" for file in self.folder.files if not file.problem]

    def material(self) -> list[str]:
        """本文の行と名前の例。"""
        names = [f"- {data_tag.one_line(file.name)}" for file in self.folder.files]
        return [*self.body(), *names[: data_tag.MAX_FOLDER_NAMES]]

    def mark(self) -> str | None:
        return self.folder.names_mark()

    def groups(self) -> str | None:
        """束と拡張子の行の顔ぶれの印。1 件 1 行から落としたまとめは束を決めないので None。"""
        return None if self.replaced is not None else data_tag.groups_mark(self.bundles, self.rest)

    def stats(self) -> dict[str, int]:
        lines = self.replaced.stats() if self.replaced is not None else {}
        rows = {key: lines.get(key, 0) for key in ("rows_kept", "rows_new", "rows_reused", "waiting")}
        return rows | {"bundles": len(self.bundles), "bundles_asked": len(self.explained),
                       "bundles_waiting": self.queue.waiting}  # fmt: skip


@dataclass
class _Plan:
    """1 フォルダの書き直しの段取り。本文は ``entries``（1 件 1 行か、束とまとめ）、ここはフォルダの呼び出しのこと。"""

    entries: _Lines | _Grouped
    received: str | None = None  # 以前のメタデータから引き継ぐ受領元
    keys: tuple[str, ...] = ()  # フォルダについて聞く項目（空なら聞かない）
    deferred: bool = False  # フォルダの呼び出しを今回はしない・できなかった
    answers: dict = field(default_factory=dict)

    @property
    def folder(self) -> Folder:
        return self.entries.folder

    @property
    def listing(self) -> str:
        return self.entries.listing

    def take(self, answers: dict[str, dict], explained: dict[str, dict]) -> None:
        """ファイル・束の呼び出しの答えを行にする。揃わなければ、フォルダには聞かない。"""
        self.entries.take(answers, explained)
        if not self.entries.queue.done or self.deferred:
            self.deferred, self.keys = bool(self.keys), ()

    def fall_back(self) -> None:
        """本文が大きすぎる 1 件 1 行を、束の無い拡張子ごとのまとめに取り替える。"""
        assert isinstance(self.entries, _Lines)
        names = [file.name for file in self.folder.files]
        self.entries = _Grouped(self.folder, names, replaced=self.entries)

    def basis(self) -> dict[str, int]:
        """根拠ごとの件数（開けなかったものは ``unopened``）。"""
        found = self.entries.basis() + ["unopened" for file in self.folder.files if file.problem]
        return {key: found.count(key) for key in data_tag.BASIS}

    def contents(self) -> str:
        if not self.entries.queue.done or self.deferred:
            return ""
        return self.entries.mark() or ""


def _row(file: File, values: dict, basis: str, reason: str | None) -> Row:
    mark = (file.digest or "")[: data_tag.MARK_CHARS]
    return Row(file.name, values.get("kind"), values.get("summary"), mark, basis, reason)


def _legacy_received(metas: list[Meta]) -> str | None:
    """以前のメタデータで利用者が直した受領元（重複を除き、名前順に「、」でつなぐ）。"""
    values = sorted({m.values["received_from"] for m in metas if "received_from" in data_tag.kept_fields(m)})
    return "、".join(values) or None


def _plan(
    project: Path, folder: Folder, examiner: Examiner, known: dict[str, dict], fields: tuple[Field, ...], log: RunLog
) -> _Plan:
    """行を引き継ぎ・以前のメタデータ・この実行で聞いた値から作り、LLM に聞くファイルを決める（まだ聞かない）。"""
    tag = folder.tag if folder.tag is not None and not folder.tag.problem else None
    if folder.listing == "lines":
        files = [examiner.digest(file) for file in folder.files]
        folder = replace(folder, files=tuple(new or old for new, old in zip(files, folder.files, strict=True)))
        lines = _Lines(folder, queue=_Queue(waiting=files.count(None)))
        ready = [file for file in files if file is not None and file.problem is None]
        legacy = read_legacy(project, {file.digest for file in ready if file.digest})
        metas = [meta for file in ready if (meta := lines.place(file, tag, legacy, known, examiner, log))]
        lines.queue.untried("data_tag", lines.key)
        plan = _Plan(lines, received=_legacy_received(metas))
        if len("\n".join(lines.body()).encode("utf-8")) > data_tag.MAX_TAG_BYTES - HEAD_ROOM:
            lines.queue = _Queue()  # まとめにするので、聞かず、待ちにも数えない
            plan.fall_back()
            log.event_sync(
                "data_tag_grouped", stage="patrol", folder=folder.path, files=len(folder.files), reason="too_large"
            )
    else:
        if tag is None or tag.values.get("listing") != "grouped":
            log.event_sync(
                "data_tag_grouped", stage="patrol", folder=folder.path, files=len(folder.files), reason="count"
            )
        plan = _Plan(_bundle(project, folder, tag, log))
    # 束を決めたまとめは、束の顔ぶれが変わったときだけ概要・話題を聞き直す（#3503）
    if (groups := plan.entries.groups()) is not None:
        changed = tag is None or tag.values.get("groups") != groups
    else:
        changed = tag is None or tag.values.get("contents") != plan.entries.mark()
    edited = tag.edited() if tag is not None else []
    asked = [key for key in data_tag.FOLDER_FIELDS if key not in edited and (changed or tag is None)]
    missing = project_fields.missing(tag.values, fields) if tag is not None else tuple(f.name for f in fields)
    plan.keys = (*asked, *missing)
    return plan


def _mails(project: Path, folder: Folder, files: list[File], log: RunLog) -> dict[str, data_tag.Mail]:
    """フォルダの ``.eml``・``.msg`` のヘッダから決めたこと（名前 → ``Mail``）。ヘッダ部だけを読む（#3503・#3526）。"""
    # stellar:debt(perf) 整備の要るフォルダのたびに全件のヘッダを読み直す。upgrade: data-hashes.json に印で持つ
    mails: dict[str, data_tag.Mail] = {}
    started, failed, size = time.monotonic(), 0, 0
    emails = [file for file in files if excerpt.format_of(file.name) in ("email", "outlook")]
    for file in emails:
        headers = excerpt.mail_headers(project / DATA_RELDIR / file.path, data_tag.MAIL_HEADERS)
        if headers is None:
            failed += 1
            continue
        mails[file.name] = data_tag.mail_of(headers)
        size += min(file.size, excerpt.MAIL_HEAD_BYTES)
    if emails:
        log.event_sync(
            "data_tag_headers_read",
            stage="patrol",
            folder=folder.path,
            files=len(emails),
            automatic=sum(mail.automatic for mail in mails.values()),
            failed=failed,
            bytes=size,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
    return mails


def _bundle(project: Path, folder: Folder, tag: Tag | None, log: RunLog) -> _Grouped:
    """件数で grouped になるフォルダの束を決め、印の合う行は引き継ぎ、ほかは説明を聞く束にする（#3503）。"""
    files = [file for file in folder.files if file.problem is None]
    found, rest, dropped = data_tag.bundles([file.name for file in files], _mails(project, folder, files, log))
    grouped = _Grouped(folder, rest + [file.name for file in folder.files if file.problem], found)
    old = tag.bundles if tag is not None else {}
    for bundle in found:
        if line := old.get(bundle.mark):
            grouped.described[bundle.mark] = data_tag.bundle_relined(bundle, line)  # 例の名前を今の書き方に（#3534）
        else:
            grouped.queue.jobs.append(bundle)
        log.event_sync(
            "data_tag_bundled", stage="patrol", folder=folder.path, rule=bundle.rule, files=len(bundle.names),
            bundle=bundle.mark, outcome="kept" if line else "new",
        )  # fmt: skip
    if dropped:
        log.event_sync("data_tag_bundles_capped", stage="patrol", folder=folder.path, kept=len(found), dropped=dropped)
    grouped.queue.untried("data_bundle_tag", grouped.key)
    return grouped


def _backup(project: Path, folder: Folder, log: RunLog) -> None:
    """読めない ``TAG.md`` を同じバイト列で退避する（作り直す前に）。"""
    try:
        data = (project / DATA_RELDIR / folder.path / TAG_NAME).read_bytes()
    except OSError:
        return
    name = f"TAG-{sha256(data).hexdigest()[:16]}.md"
    records._keep(project, TAG_BACKUP_RELDIR, name, data)
    log.event_sync(
        "data_tag_backed_up",
        stage="patrol",
        level="warning",
        folder=folder.path,
        file=(TAG_BACKUP_RELDIR / name).as_posix(),
        reason=folder.tag.problem if folder.tag else None,
    )


def _compose(plan: _Plan, run_id: str) -> bytes:
    folder = plan.folder
    tag = folder.tag if folder.tag is not None and not folder.tag.problem else None
    previous = tag.values if tag is not None else {}
    edited = tag.edited() if tag is not None else []
    values = {key: plan.answers.get(key, previous.get(key)) for key in data_tag.FOLDER_FIELDS}
    values["received_from"] = (
        previous["received_from"]
        if isinstance(previous.get("received_from"), str)
        else plan.received or data_tag.received_default(folder.path)
    )
    old = previous.get("tag_digests") or {}
    digests = {
        key: old[key] if key in edited and key in old else data_tag.value_digest(values[key])
        for key in data_tag.FOLDER_FIELDS
    }
    answered = {key: plan.answers[key] for key in plan.answers if key not in data_tag.FOLDER_FIELDS}
    project = project_fields.children(previous) | answered if (answered or project_fields.KEY in previous) else None
    files = len(folder.files)
    contents = plan.contents()
    groups = plan.entries.groups()
    groups = groups if groups is None or contents else ""  # 揃わなければ空（次の実行が聞き直す）
    body, basis = plan.entries.body(), plan.basis()
    fields = (values, project, files, plan.listing, contents, digests)
    # 中身が前と同じなら前の tagged_run_id を引き継ぎ、実行の ID だけで書き直さない（#3531）
    if tag is not None and isinstance(previous_run := previous.get("tagged_run_id"), str):
        if (same := data_tag.compose(*fields, previous_run, body, basis, groups)) == tag.raw:
            return same
    return data_tag.compose(*fields, run_id, body, basis, groups)


def _write_tag(project: Path, plan: _Plan, data: bytes) -> str | None:
    """``TAG.md`` を書く。書けたら ``None``、書かなかったら理由の名前（``unchanged``・``tag_changed``）。"""
    folder = plan.folder
    before = folder.tag.raw if folder.tag is not None and not folder.tag.problem else None
    with pinned_directory(project, DATA_RELDIR / folder.path) as (directory, dir_fd):
        current = records._read_optional(directory, dir_fd, TAG_NAME)
        if current == data:
            return "unchanged"
        if folder.tag is not None and not folder.tag.problem and current != before:
            return "tag_changed"
        if folder.tag is None and current is not None:
            return "tag_changed"
        records.replace_file(directory, dir_fd, TAG_NAME, data)
        if records._read_optional(directory, dir_fd, TAG_NAME) != data:
            raise Failed("verify_mismatch")
    return None


def _topics(found: Scan) -> list[str]:
    """既存の話題の名前（タグのあるフォルダから）。"""
    tags = [folder.tag for folder in found.folders if folder.tag is not None and not folder.tag.problem]
    return sorted({topic for tag in tags if isinstance(topic := tag.values.get("topic"), str) and topic})


def _scanned(log: RunLog, found: Scan, limit: int) -> None:
    log.event_sync(
        "data_tag_scanned",
        stage="patrol",
        **counts(found),
        grouped=sum(folder.listing == "grouped" for folder in found.folders),
        loose=len(found.loose),
        cached=len(found.cache),
        limit=limit,
    )


def _idle(outcome: str, limit: int, found: Scan | None) -> dict:
    """LLM を呼ばなかった実行の ``tag``（``dry_run``・``limit_zero``・``nothing_to_do`` など）。"""
    empty = Scan([], [], [], [], {})
    base = counts(found) if found else dict.fromkeys(counts(empty), 0)
    zero = dict.fromkeys(("examined", "examined_bytes", "processed", "written", "reused", "changed", "failed"), 0)
    return {
        "outcome": outcome,
        "limit": limit,
        **base,
        **zero,
        **basis_counts(found or empty),
        "remaining": _pending_count(base),
        "budget": None,
        "unsupported": found.unsupported if found else [],
        "excerpt_failed": [],
        "results": [],
    }


def run_tags(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    backend_name: str,
    definition: Definition | None = None,
    known: dict[str, dict] | None = None,
    asked: list[dict] | None = None,
) -> dict:
    """整備の要るフォルダの ``TAG.md`` を書き直し、``tag`` を返す。``limit`` は LLM の呼び出しの数。

    ``known`` はこの実行で直置きのファイルについて聞いた値（内容の sha256 → 値）、``asked`` はその呼び出しの結果。
    """
    fields = definition.fields if definition else ()
    known = known or {}
    asked = asked or []
    found = scan(project, log, fields)
    _scanned(log, found, limit)
    base = counts(found)
    examiner = Examiner(project, log, {p: e for p, e in found.cache.items() if p not in found.gone})
    folders = _retry(found.folders, examiner) if limit > 0 else found.folders
    pending = tagging.untried(
        [folder for folder in folders if folder.state in PENDING], "data_folder_tag", lambda f: f.path
    )
    manual = tagging.MANUAL_DATA_SWEEP.get()
    halted = manual.halted if manual is not None else None
    if (limit == 0 or not pending) and not asked and not halted:
        write_cache(project, examiner.cache, found.cache, log)
        outcome = "limit_zero" if _pending_count(base) and limit == 0 else "nothing_to_do"
        return _idle(outcome, limit, replace(found, folders=folders))  # 読み直した後の件数（#3609）
    plans = _select(project, pending, limit, examiner, known, fields, log)
    write_cache(project, examiner.cache, found.cache, log)
    lines = [plan.entries for plan in plans if isinstance(plan.entries, _Lines)]
    jobs = [(file, ("kind", "summary")) for entries in lines for file in entries.queue.jobs]
    files = asyncio.run(ask_files(project, jobs, backend_name, log)) if jobs else []
    answers = {item["path"]: item for item in files if item.get("values")}
    bundled = [plan.entries for plan in plans if isinstance(plan.entries, _Grouped) and plan.entries.queue.jobs]
    bundles = asyncio.run(_ask_bundles(project, bundled, backend_name, log)) if bundled else []
    explained = {item["path"]: item for item in bundles if item.get("values")}
    for plan in plans:
        plan.take(answers, explained)
    asking = [plan for plan in plans if plan.keys]
    topics = _topics(found)
    folders = asyncio.run(_ask_folders(project, asking, topics, backend_name, log, definition)) if asking else []
    replies = {item["path"]: item for item in folders}
    calls = [*asked, *files, *bundles, *folders]
    results = [_result(item) for item in calls if item["outcome"] == "failed"]
    writes = [_write_one(project, plan, replies.get(plan.folder.path), log) for plan in plans]
    results += writes
    outcomes = [item["outcome"] for item in writes]
    written, changed, failed = outcomes.count("written"), outcomes.count("changed"), outcomes.count("failed")
    failed += sum(item["outcome"] == "failed" for item in calls)
    rescanned = scan(project, fields=fields)
    after = counts(rescanned)
    retried = {path for plan in plans if isinstance(plan.entries, _Lines) for path in plan.entries.retried}
    unprocessed = sum(item["outcome"] == "deferred" for item in calls)
    numbers: dict[str, Any] = {
        "examined": examiner.examined,
        "examined_bytes": examiner.examined_bytes,
        "processed": len(calls) - unprocessed,
        "written": written,
        "reused": sum(plan.entries.stats()["rows_reused"] for plan in plans),
        "changed": changed,
        "failed": failed,
        "remaining": _pending_count(after),
        **basis_counts(rescanned),
        **_image_counts([*asked, *files], retried),
    }
    if manual is not None and manual.halted:
        numbers.update(halted=manual.halted, unprocessed=unprocessed)
    log.event_sync("data_tag_settled", stage="patrol", **numbers, budget=examiner.budget)
    if failed:
        log.mark_failed("data_tag_failed", count=failed)
    # 名前と大きさで書けたもの（LLM が答えたもの）だけ。答えられなかったものは results の失敗に出る
    answered = [r for r in [*asked, *files] if r.get("excerpt") and r["outcome"] == "answered"]
    excerpt_failed = [{"path": r["path"], "reason": r["excerpt"]} for r in answered]
    return {
        "outcome": "processed",
        "limit": limit,
        **base,
        **numbers,
        "budget": examiner.budget,
        "unsupported": found.unsupported + examiner.unreadable,
        "excerpt_failed": excerpt_failed,
        "results": results,
    }


def _image_counts(calls: list[dict], retried: set[str]) -> dict[str, int]:
    """画像を載せて答えを得た件数・載せられず名前だけで聞いた件数・名前だけの行を聞き直した件数（#3560）。"""
    images = [item.get("images") for item in calls]
    asked = sum(item["path"] in retried for item in calls)
    return {"images_sent": images.count("sent"), "images_dropped": images.count("dropped"), "images_retried": asked}


def _retry(folders: list[Folder], examiner: Examiner) -> list[Folder]:
    """開けないまま落ち着いたフォルダのファイルを、実行のたびに読み直してみる（#3502）。読めたら指紋が変わり作り直す。
    host では印だけを残し、作り直しは次の実行の子に任せる（host では LLM を呼ばない）。

    同じ実行で聞いたフォルダ（``tagging.untried`` で外れる）の印だけが変わったファイルも、LLM に聞かずに読み直す。
    中身が同じなら整備済みに戻る（#3609）。"""
    fresh = {folder.path for folder in tagging.untried(folders, "data_folder_tag", lambda f: f.path)}
    retried = []
    for folder in folders:
        settled = folder.state not in PENDING and folder.listing == "lines"
        asked = folder.state == "unexamined" and folder.path not in fresh
        files = tuple(examiner.digest(file) or file for file in folder.files) if settled or asked else folder.files
        retried.append(replace(folder, files=files) if confinement.is_confined() else folder)
    return retried


def _select(
    project: Path,
    pending: list[Folder],
    limit: int,
    examiner: Examiner,
    known: dict[str, dict],
    fields: tuple[Field, ...],
    log: RunLog,
) -> list[_Plan]:
    """整備する順にフォルダの段取りを作り、読む量の上限に当たったら止める。LLM の呼び出しは ``limit`` 回まで。

    呼び出しが尽きた後も、この実行で値を知ったファイル（``known``）を含むフォルダは、聞かずに揃った行までを書く（#3531）。
    """
    budget, plans = limit, []
    for folder in pending:
        if examiner.budget:
            break
        if budget <= 0 and not any(file.digest in known for file in folder.files):
            continue
        if folder.tag is not None and folder.tag.problem:
            try:
                _safe(_backup, project, folder, log)
            except Failed as failure:  # 退避できなければ作り直さない（次の実行でやり直す）
                log.event_sync("data_folder_tag_failed", stage="patrol", level="error", folder=folder.path,
                               reason="backup_failed", detail=failure.fields.get("detail"))  # fmt: skip
                continue
        plan = _plan(project, folder, examiner, known, fields, log)
        budget -= plan.entries.queue.cut(max(0, budget))
        if not plan.entries.queue.waiting and plan.keys:  # 聞く行がすべて答えられたら、フォルダにも聞く
            plan.deferred = budget <= 0
            if not plan.deferred:
                budget -= 1
        plans.append(plan)
    return plans


def _result(item: dict) -> dict:
    return {"path": item["path"], "outcome": item["outcome"], "reason": item.get("reason")}


def _write_one(project: Path, plan: _Plan, reply: dict | None, log: RunLog) -> dict:
    """1 フォルダの ``TAG.md`` を書き、結果を返す（``written``・``unchanged``・``changed``・``failed``）。

    フォルダの呼び出しに失敗したら、揃った行だけを書く（``contents`` は空。次の実行が聞き直す）。
    """
    path = plan.folder.path
    started = time.monotonic()
    if reply is not None and "values" in reply:
        plan.answers = reply["values"]
    elif reply is not None:
        plan.deferred, plan.keys = True, ()
    try:
        data = _compose(plan, log.run_id)
        if len(data) > data_tag.MAX_TAG_BYTES and plan.listing == "lines":  # 答えた行で大きくなりすぎた
            plan.fall_back()
            log.event_sync("data_tag_grouped", stage="patrol", folder=path, files=len(plan.folder.files),
                           reason="too_large")  # fmt: skip
            data = _compose(plan, log.run_id)
        skipped = _safe(_write_tag, project, plan, data)
    except Failed as failure:
        log.event_sync(
            "data_folder_tag_failed", stage="patrol", level="error", folder=path, reason=failure.reason,
            **failure.fields,
        )  # fmt: skip
        return {"path": path, "outcome": "failed", "reason": failure.reason}
    if skipped == "tag_changed":
        log.event_sync("data_tag_changed", stage="patrol", level="warning", file=path, reason=skipped)
        return {"path": path, "outcome": "changed", "reason": skipped}
    stats = plan.entries.stats()
    log.event_sync(
        "data_folder_tagged",
        stage="patrol",
        folder=path,
        outcome=skipped or "written",
        listing=plan.listing,
        rows_kept=stats["rows_kept"],
        rows_new=stats["rows_new"],
        rows_reused=stats["rows_reused"],
        waiting=stats["waiting"],
        unread=data_tag.unread_of(plan.basis(), len(plan.folder.files)),
        bundles=stats["bundles"],
        bundles_asked=stats["bundles_asked"],
        bundles_waiting=stats["bundles_waiting"],
        asked=list(plan.answers),
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return {"path": path, "outcome": skipped or "written", "reason": None}


def _safe(action, *args):  # noqa: ANN001, ANN202 - 書き込みの OSError を 1 件の失敗にする
    try:
        return action(*args)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        raise Failed("write_failed", detail=type(exc).__name__, errno=exc.errno, winerror=winerror) from exc
    except (SessionLockError, records.JournalError) as exc:
        raise Failed("write_failed", detail=str(exc)) from exc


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
    """``patrol --target data`` の段: 整備定義 → 直置きのファイルをしまう → タグ → 目次（#3501）。

    ``dry_run`` なら中身も読まず何も書かない。タグは LLM の呼び出し ``limit`` 回まで（直置きのファイルに聞いた分を
    含む）、しまう先の判断は ``judge_limit`` 件まで（#3433）。

    案件の整備定義 ``.doggies/doberman/definitions/data.md``（#3255）と ``2_Data/MAINTENANCE.md``（#3393）は段の最初に
    読み、拒否されたら何もしない（``tag.outcome`` は ``definition_rejected``・``maintenance_rejected``、終了コード 1）。

    ``steps`` は行う段（#3399）。``bury``（``data_bury.bury_data``）は直置きのファイルを ``MAINTENANCE.md`` のフォルダ、
    残りを ``{YYYYMMDD}_{短い名前}/`` へ移す。直置きのファイルについて LLM に聞くのは ``tag`` も行う実行だけで、
    ``bury`` だけの実行は、記録済みの判断と以前のメタデータで決まるものだけを移す。
    """
    from doggies.commands.doberman import data_bury, data_index  # どちらも data_tags を読み込むので、ここで読み込む

    index: dict = {"path": data_index.INDEX_PATH}
    loaded = definitions.load(project, "data", log, reserved=data_tag.RESERVED_NAMES)
    summary = {"definition": loaded.summary()}
    if loaded.rejection is not None:
        skipped = {"outcome": "skipped", "reason": "definition_rejected", "listed": 0}
        return summary | {"tag": _idle("definition_rejected", limit, None), "index": index | skipped}
    layout = layouts.load(project, "data", log)
    if layout.outcome != "absent":
        summary["maintenance"] = layout.summary()
    if layout.rejection is not None:
        skipped = {"outcome": "skipped", "reason": "maintenance_rejected", "listed": 0}
        return summary | {"tag": _idle("maintenance_rejected", limit, None), "index": index | skipped}
    if not (project / DATA_RELDIR).is_dir():
        missing = {"outcome": "data_dir_missing", "reason": None, "listed": 0}
        if not dry_run and (project / data_index.INDEX_PATH).is_file():
            missing = data_index.regenerate_index(project, log, loaded.fields)
        else:
            log.event_sync("data_index_written", stage="patrol", outcome="data_dir_missing", listed=0)
        return summary | {"tag": _idle("data_dir_missing", limit, None), "index": index | missing}
    result: dict = dict(summary)
    loose: dict = {"known": {}, "asked": []}
    if "bury" in steps:
        result["bury"], loose = data_bury.bury_data(
            project, log, layout.maintenance, limit=limit if "tag" in steps else 0, judge_limit=judge_limit,
            backend_name=backend_name, dry_run=dry_run,
        )  # fmt: skip
    if dry_run:
        if "tag" in steps:
            found = scan(project, log, loaded.fields)
            _scanned(log, found, limit)
            result["tag"] = _idle("dry_run", limit, found)
        return result | {"index": index | {"outcome": "dry_run", "reason": None}}
    if "tag" in steps:
        result["tag"] = run_tags(
            project, log, limit=max(0, limit - len(loose["asked"])), backend_name=backend_name,
            definition=loaded.definition, known=loose["known"], asked=loose["asked"],
        )  # fmt: skip
        result["tag"]["limit"] = limit
    return result | {"index": index | data_index.regenerate_index(project, log, loaded.fields)}


#: 利用者に見せる理由の説明。対応の無い名前はそのまま出す。
_REASONS = {
    "call_failed": "LLM を呼び出せませんでした",
    **tagging.REASON_TEXT,
    "invalid_output": "LLM の応答が決まった形ではありませんでした",
    "write_failed": "タグを書き込めませんでした",
    "verify_mismatch": "書いたタグを読み直すと内容が違いました",
    "unexpected_error": "想定外のエラーが起きました",
    "data_changed": "実行中にデータが変わりました",
    "tag_changed": "実行中に TAG.md が書き換えられました",
    "too_large": "資料が大きすぎるので LLM には渡しませんでした",
    records.PATH_TOO_LONG: (
        "パスが長すぎます。Windows の 260 文字の上限を超えています。プロジェクトを浅い場所へ移してください"
    ),
    **data_tag.UNREAD_REASONS,
}


def _why(reason: str | None) -> str:
    return _REASONS.get(reason or "", reason or "")
