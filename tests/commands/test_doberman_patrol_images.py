"""``patrol --target data`` でスキャンした PDF と画像を、画像として LLM に渡す（#3560）。

実 LLM は呼ばない。``data_tags.resolve`` を偽の backend に差し替える（``test_doberman_patrol_data`` と同じ）。
"""

from __future__ import annotations

import base64
import io
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from doggies.commands.doberman import excerpt
from doggies.domain.common.ports import TurnImage, TurnResult
from doggies.domain.doberman import data_tag
from tests.commands.test_doberman_patrol_data import (
    _DATA,
    _OLD,
    _Fake,
    _basis,
    _events,
    _file_of,
    _patrol,
    _rows,
    _snapshot,
    _tag,
    _tag_text,
    project as _data_project,  # noqa: F401 -- fixture（下の project が受ける）
)

_SCANS = "20261120_スキャン/"


@pytest.fixture
def project(_data_project: Path) -> Path:  # noqa: F811 -- 取り込んだ fixture を受ける引数
    """``test_doberman_patrol_data`` と同じ作り物のプロジェクト。"""
    return _data_project


_READ = data_tag.BASIS["read"]


def _picture(size: tuple[int, int] = (1200, 1700)) -> Image.Image:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for top in range(100, size[1] - 100, 80):
        draw.rectangle((100, top, size[0] - 100, top + 30), fill="black")
    return image


def _scan(path: Path, pages: int) -> None:
    pdf = canvas.Canvas(str(path))
    for _ in range(pages):
        pdf.drawImage(ImageReader(_picture()), 0, 0, width=595, height=842)
        pdf.showPage()
    pdf.save()


class _ImageFake(_Fake):
    """画像を受け付ける偽の backend。ファイルごとに受け取った画像を残す。"""

    accepts_images = True

    def __init__(self, reply=None) -> None:
        super().__init__(*([reply] if reply else []))
        self.images: dict[str, tuple[TurnImage, ...]] = {}

    async def turn(self, prompt: str, images=()) -> TurnResult:  # noqa: ANN001
        if (path := _file_of(prompt)) is not None:
            self.images[path] = tuple(images)
        return await super().turn(prompt)


class _Refused(RuntimeError):
    def __init__(self, reason: str | None) -> None:
        super().__init__("refused")
        if reason is not None:
            self.reason = reason


class _Wrapped(RuntimeError):
    """backend の分類つきの失敗（依頼を渡すときの失敗は元の型を ``original_type`` に残す）。"""

    reason = "provider_error"

    def __init__(self, original_type: str | None = None) -> None:
        super().__init__("wrapped")
        self.original_type = original_type


class _RefusingFake(_ImageFake):
    """画像つきの依頼だけを断る。``failure`` は理由の名前か、送出する例外を作る関数。"""

    def __init__(self, failure: str | Callable[[], Exception] | None) -> None:
        super().__init__()
        self.failure: Callable[[], Exception] = failure if callable(failure) else (lambda: _Refused(failure))
        self.calls: list[tuple[str | None, int]] = []

    async def turn(self, prompt: str, images=()) -> TurnResult:  # noqa: ANN001
        self.calls.append((_file_of(prompt), len(images)))
        if images:
            raise self.failure()
        return await super().turn(prompt, images)


def _chained() -> Exception:
    error = _Wrapped()
    error.__cause__ = ConnectionResetError("reset")
    return error


def _settled(project: Path) -> dict:
    return next(e["payload"] for e in _events(project) if e["event"] == "data_tag_settled")


def _row(project: Path, folder: str, name: str) -> str:
    return next(row for row in _rows(project, folder) if row.startswith(f"- {name} | "))


def _counted(project: Path, folder: str) -> dict[str, int]:
    """``TAG.md`` の根拠の件数。合計は本文の行（印のある行）の数と同じでなければならない。"""
    tag = _tag(project, folder)
    assert sum(tag["basis"].values()) == len(_rows(project, folder)), tag["basis"]
    return tag["basis"]


def _scans(project: Path) -> Path:
    folder = project / _DATA / _SCANS
    folder.mkdir()
    return folder


def test_ac2_a_scanned_pdf_is_tagged_from_its_page_images(project, monkeypatch):
    _scan(_scans(project) / "定款.pdf", 2)
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0
    sent = fake.images[f"{_SCANS}定款.pdf"]
    assert len(sent) == 2 and all(image.media_type == "image/jpeg" for image in sent)
    assert all(Image.open(io.BytesIO(image.data)).format == "JPEG" for image in sent)
    prompt = next(p for p in fake.prompts if _file_of(p) == f"{_SCANS}定款.pdf")
    assert "## 中身: 画像 2 枚" in prompt and "中身の抜粋: なし" not in prompt
    assert _basis(_row(project, _SCANS, "定款.pdf")) == _READ
    assert _settled(project) | {"images_sent": 1, "images_dropped": 0} == _settled(project)
    started = next(e["payload"] for e in _events(project) if e["event"] == "data_tag_started" and "定款" in str(e))
    assert started["images"] == 2 and started["image_bytes"] == sum(len(image.data) for image in sent)


def test_ac3_image_files_are_tagged_from_the_image(project, monkeypatch):
    folder = _scans(project)
    _picture((800, 600)).save(folder / "画面.png")
    _picture((3000, 2000)).save(folder / "ホワイトボード.jpg")
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0
    for name in ("画面.png", "ホワイトボード.jpg"):
        assert len(fake.images[f"{_SCANS}{name}"]) == 1
        assert _basis(_row(project, _SCANS, name)) == _READ
        prompt = next(p for p in fake.prompts if _file_of(p) == f"{_SCANS}{name}")
        assert "形式: 画像" in prompt and "## 中身: 画像 1 枚" in prompt


def test_ac4_a_pdf_with_a_text_layer_is_asked_exactly_as_before(project, monkeypatch):
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0
    path = f"{_OLD}市場調査レポート.pdf"
    target = project / _DATA / path
    found = excerpt.excerpt(target)
    before = data_tag.build_file_prompt(
        path, target.stat().st_size, "PDF", (found.text, found.truncated, found.problem), ("kind", "summary")
    )
    assert next(p for p in fake.prompts if _file_of(p) == path) == before
    assert fake.images[path] == ()  # 画像の口を使わずに聞く
    assert all(images == () for file, images in fake.images.items() if not file.startswith("写真/"))


def test_ac5_a_long_pdf_and_a_broken_image_stay_within_the_limits_and_patrol_goes_on(project, monkeypatch):
    folder = _scans(project)
    _scan(folder / "契約書.pdf", 3)
    (folder / "壊れた.jpg").write_bytes(b"\xff\xd8\xff not really a jpeg")
    code, payload = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0 and payload["tag"]["failed"] == 0
    assert len(fake.images[f"{_SCANS}契約書.pdf"]) == excerpt.IMAGE_PAGES
    assert _basis(_row(project, _SCANS, "契約書.pdf")) == data_tag.BASIS["partial"]
    assert fake.images[f"{_SCANS}壊れた.jpg"] == ()
    assert _basis(_row(project, _SCANS, "壊れた.jpg")) == "名前だけ（ファイルが壊れているので中身を読めません）"


def test_ac6_a_backend_without_images_gets_the_name_only_request(project, monkeypatch):
    _scan(_scans(project) / "定款.pdf", 1)
    code, _ = _patrol(project, _Fake(), monkeypatch)
    assert code == 0
    assert _basis(_row(project, _SCANS, "定款.pdf")) == "名前だけ（画像を渡せない接続先なので、名前だけで書きました）"
    assert _settled(project) | {"images_sent": 0, "images_dropped": 1} == _settled(project)


def test_ac6_a_refused_image_is_asked_again_once_without_it(project, monkeypatch):
    _scan(_scans(project) / "定款.pdf", 1)
    code, payload = _patrol(project, fake := _RefusingFake("provider_error"), monkeypatch)
    assert code == 0 and payload["tag"]["failed"] == 0
    assert [call for call in fake.calls if call[0] == f"{_SCANS}定款.pdf"] == [
        (f"{_SCANS}定款.pdf", 1),
        (f"{_SCANS}定款.pdf", 0),
    ]
    prompt = next(p for p in fake.prompts if _file_of(p) == f"{_SCANS}定款.pdf")
    assert "中身の抜粋: なし（image_rejected）" in prompt
    assert (
        _basis(_row(project, _SCANS, "定款.pdf"))
        == "名前だけ（LLM が画像を受け付けなかったので、名前だけで書きました）"
    )
    [rejected] = [e["payload"] for e in _events(project) if e["event"] == "data_tag_image_rejected"]
    assert rejected | {"file": f"{_SCANS}定款.pdf", "detail": "_Refused"} == rejected
    assert _settled(project) | {"images_sent": 0, "images_dropped": 1} == _settled(project)


def test_ac6_a_failure_unrelated_to_images_is_not_asked_again(project, monkeypatch):
    _scan(_scans(project) / "定款.pdf", 1)
    code, _ = _patrol(project, fake := _RefusingFake("auth_required"), monkeypatch)
    assert code == 1
    assert [call for call in fake.calls if call[0] == f"{_SCANS}定款.pdf"] == [(f"{_SCANS}定款.pdf", 1)]
    failed = [e["payload"] for e in _events(project) if e["event"] == "data_tag_failed"]
    assert [(e["file"], e["reason"]) for e in failed] == [(f"{_SCANS}定款.pdf", "call_failed")]
    assert not any(e["event"] == "data_tag_image_rejected" for e in _events(project))


@pytest.mark.parametrize(
    "failure",
    [
        lambda: TimeoutError("raw"),
        lambda: ConnectionError("raw"),
        lambda: _Wrapped("CLIConnectionError"),
        lambda: _Wrapped("BrokenPipeError"),
        _chained,
    ],
    ids=["timeout", "connection", "cli-connection", "broken-pipe", "caused-by-reset"],
)
def test_ac6_connection_and_timeout_failures_are_not_blamed_on_images(project, monkeypatch, failure):
    """分類を持たない生の例外や、元が接続・時間切れの失敗は、画像のせいにせず聞き直さない。"""
    _scan(_scans(project) / "定款.pdf", 1)
    code, _ = _patrol(project, fake := _RefusingFake(failure), monkeypatch)
    assert code == 1
    assert [call for call in fake.calls if call[0] == f"{_SCANS}定款.pdf"] == [(f"{_SCANS}定款.pdf", 1)]
    assert not any(e["event"] == "data_tag_image_rejected" for e in _events(project))


def _as_before_images(project: Path, folder: str, name: str, reason: str) -> None:
    """行を、画像を渡す前の版が書いた「名前だけ」の行に戻す。"""
    path = project / _DATA / folder / "TAG.md"
    row = _row(project, folder, name)
    old = row.replace(_basis(row), f"{data_tag.BASIS['name_only']}（{data_tag.UNREAD_REASONS[reason]}）")
    path.write_text(_tag_text(project, folder).replace(row, old), encoding="utf-8")


def test_rows_written_name_only_before_images_are_asked_again_once(project, monkeypatch):
    folder = _scans(project)
    _scan(folder / "定款.pdf", 1)
    _picture((800, 600)).save(folder / "画面.png")
    _patrol(project, _ImageFake(), monkeypatch)
    _as_before_images(project, _SCANS, "定款.pdf", "no_text_layer")
    _as_before_images(project, _SCANS, "画面.png", "unsupported_format")
    kept = _row(project, _OLD, "提案.pptx")

    code, payload = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0 and sorted(fake.images) == [f"{_SCANS}定款.pdf", f"{_SCANS}画面.png"]
    assert {_basis(_row(project, _SCANS, name)) for name in ("定款.pdf", "画面.png")} == {_READ}
    assert _counted(project, _SCANS) == {"read": 2}
    assert _settled(project)["images_retried"] == 2 and payload["tag"]["remaining"] == 0
    assert _row(project, _OLD, "提案.pptx") == kept

    code, payload = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0 and fake.prompts == [] and payload["tag"]["outcome"] == "nothing_to_do"


def test_a_row_that_still_cannot_get_images_is_not_asked_again_and_again(project, monkeypatch):
    _scan(_scans(project) / "定款.pdf", 1)
    _patrol(project, _Fake(), monkeypatch)
    _as_before_images(project, _SCANS, "定款.pdf", "no_text_layer")

    code, _ = _patrol(project, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.files == [f"{_SCANS}定款.pdf"]
    assert _basis(_row(project, _SCANS, "定款.pdf")) == "名前だけ（画像を渡せない接続先なので、名前だけで書きました）"
    assert _settled(project) | {"images_retried": 1, "images_dropped": 1} == _settled(project)
    assert _counted(project, _SCANS) == {"name_only": 1}

    code, payload = _patrol(project, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.prompts == [] and payload["tag"]["outcome"] == "nothing_to_do"


def test_a_row_waiting_for_the_limit_keeps_its_line(project, monkeypatch):
    """聞き直しも --limit に数える。上限で聞けなかった行は今の行のまま残り、次の実行が聞く。件数は行と合う。"""
    folder = _scans(project)
    _scan(folder / "定款.pdf", 1)
    _scan(folder / "登記.pdf", 1)
    _patrol(project, _ImageFake(), monkeypatch)
    _as_before_images(project, _SCANS, "定款.pdf", "no_text_layer")
    _as_before_images(project, _SCANS, "登記.pdf", "no_text_layer")
    before = _row(project, _SCANS, "登記.pdf")

    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch, "--limit", "0")
    assert code == 0 and fake.prompts == [] and _row(project, _SCANS, "登記.pdf") == before
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch, "--limit", "1")
    assert code == 0 and len(fake.files) == 1
    assert sorted(_basis(row) for row in _rows(project, _SCANS)) == sorted([_READ, _basis(before)])
    assert _counted(project, _SCANS) == {"read": 1, "name_only": 1}
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch, "--limit", "1")
    assert code == 0 and len(fake.files) == 1 and _counted(project, _SCANS) == {"read": 2}


def test_ac8_images_leave_no_file_behind(project, monkeypatch):
    folder = _scans(project)
    _scan(folder / "定款.pdf", 2)
    _picture((800, 600)).save(folder / "画面.png")
    scratch = project.parent / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = {path for path in _snapshot(project / _DATA) if not path.endswith("TAG.md")}
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0 and len(fake.images[f"{_SCANS}定款.pdf"]) == 2
    assert {path for path in _snapshot(project / _DATA) if not path.endswith("TAG.md")} == before
    assert list(scratch.iterdir()) == []


def test_images_are_not_written_to_the_runlog(project, monkeypatch):
    _scan(_scans(project) / "定款.pdf", 1)
    code, _ = _patrol(project, fake := _ImageFake(), monkeypatch)
    assert code == 0
    [image] = fake.images[f"{_SCANS}定款.pdf"]
    logs = b"".join(p.read_bytes() for p in (project / ".doggies/logs").rglob("*") if p.is_file())
    assert base64.b64encode(image.data)[:64] not in logs and image.data[:64] not in logs


@pytest.mark.parametrize("fake", [_ImageFake, _Fake, lambda: _RefusingFake("provider_error")])
def test_3596_an_image_file_leaves_one_turn_metrics_per_answer(project, monkeypatch, fake):
    """#3596: 画像を載せた・載せられなかった・断られて聞き直した、のどれも応答 1 回ごとに 1 件（断られた回は無し）。"""
    _scan(_scans(project) / "定款.pdf", 1)
    code, _ = _patrol(project, backend := fake(), monkeypatch)
    metrics = [event for event in _events(project) if event["event"] == "turn_metrics"]
    asked = [p for p in backend.prompts if _file_of(p) == f"{_SCANS}定款.pdf"]
    assert code == 0 and len(asked) == 1
    assert len(metrics) == len(backend.prompts)
