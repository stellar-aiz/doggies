"""Provider-neutral review stickers: real PPTX round trips (#3348)."""

import importlib
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.shapes.autoshape import Shape
from pptx.util import Inches

SKILL = Path(__file__).resolve().parents[2] / "core/skills/husky/basic/consulting-slides"


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(SKILL))
    return tuple(importlib.import_module(name) for name in ("slide_kit", "deck_tools", "pptx_edit"))


def add_text(slide, text, name=None):
    shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    shape.text = text
    if name:
        shape.name = name
    return shape


@pytest.mark.parametrize("instruction", ["修正", "@doggies 修正", "@claude 修正"])
def test_generated_note_uses_neutral_addressee(tools, instruction):
    sk, _, _ = tools
    prs = Presentation()
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    assert sk.claude_note(sl, instruction).text == "@doggies 修正"
    assert sk.claude_question(sl, "確認").text == "@you 確認"


@pytest.mark.parametrize(
    "text,name",
    [
        ("@doggies 修正", None),
        ("@claude 修正", None),
        ("旧指示", "CLAUDE_NOTE"),
    ],
)
def test_note_roundtrip_listing_lint_and_cleanup(tools, tmp_path, capsys, text, name):
    _, dt, pe = tools
    prs = Presentation()
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    note = add_text(sl, text, name)
    assert dt._is_note(note) and pe._is_sticker(note)
    add_text(sl, "@you 確認")
    add_text(sl, "通常本文")
    add_text(sl, "主旨", "GHOST_POINT")
    src = tmp_path / "input.pptx"
    prs.save(src)
    notes = dt.cmd_notes(str(src), as_json=True)
    assert [(n["type"], n["note"]) for n in notes] == [
        ("instruction(@doggies)", text),
        ("question(@you)", "@you 確認"),
    ]
    for module in (dt, pe):
        module.cmd_lint(str(src))
        assert "ステッカーが残っている" in capsys.readouterr().out
        out = tmp_path / f"{module.__name__}-clean.pptx"
        module.cmd_clear_notes(str(src), str(out))
        remaining = [s.text for s in Presentation(out).slides[0].shapes if isinstance(s, Shape)]
        assert remaining == ["@you 確認", "通常本文", "主旨"]


def test_body_and_question_are_distinct_from_instructions(tools):
    _, dt, pe = tools
    prs = Presentation()
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    for text, name in [("通常本文", None), ("主旨", "GHOST_POINT"), ("@you 確認", None)]:
        shape = add_text(sl, text, name)
        assert not dt._is_note(shape)
        assert pe._is_sticker(shape) == text.startswith("@you")


def test_compare_removes_both_addressees_before_rendering(tools, tmp_path, monkeypatch):
    from PIL import Image

    _, dt, pe = tools
    prs = Presentation()
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    add_text(sl, "通常本文")
    before = tmp_path / "before.pptx"
    prs.save(before)
    for text in ("@doggies 修正", "@claude 修正", "@you 確認"):
        add_text(sl, text)
    after = tmp_path / "after.pptx"
    prs.save(after)
    observed = []

    def render(path, out_dir, quiet):
        observed.append([s.text for s in Presentation(path).slides[0].shapes if isinstance(s, Shape)])
        folder = Path(out_dir)
        folder.mkdir(parents=True)
        img = folder / "slide.png"
        Image.new("RGB", (10, 10), "white").save(img)
        return [str(img)]

    monkeypatch.setattr(dt, "cmd_render", render)
    assert pe.cmd_compare(str(before), str(after), str(tmp_path / "compare")) == ([], [], [])
    assert observed == [["通常本文"], ["通常本文"]]
