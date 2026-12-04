"""project-knowledge 同梱の publish.py の回帰テスト（#3363・#3373・#3375）。

共有版は Markdown 1 件だけを作ること、採用・変更したサニタイズの対象が本文・ファイル名に残ったら止まり、
見送りは検査しないこと、タイトル直下にナレッジサマリー（3 欄に値）と本資料の目的がこの順であること、
共有版に原資料の場所を持ち出さないこと、既存の共有版を上書きしないことを固定する。
スクリプトは本番と同じ経路（subprocess）で叩く。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLISH = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "project-knowledge" / "scripts" / "publish.py"
VERSION = "3_Work/20261120_1500_案件の学び/v1"
STAMP = "20261120_1530"
ALIAS = "部品メーカーの需要予測刷新"

LESSONS = f"""# {ALIAS}

## ナレッジサマリー
- プロジェクト/仕事名: {ALIAS}
- ナレッジ対象期間: 2026年6月〜2026年11月（6か月）
- 対象となる業務領域/顧客業界名: 精密部品製造業の需要予測・発注

## 本資料の目的
- 補修部品の発注量をデータで説明できる形にしたい担当者が、予測の単位と使い手の巻き込み方を判断できるようにする

## 期間と主な活動
- 6 か月。出荷実績の整理、予測モデルの作成、営業との週次の確認の場づくり

## 課題
- 月次の予測は誤差が大きく、営業が使わなかった

## 進め方の学び
- 予測の単位は、使う人が判断する周期（今回は週次）に合わせる
  - 営業が受注見込みを入力する場を毎週設けると、数字の根拠を説明し合うようになった

## 技術上の学び
1. 出荷頻度で品番を分け、低頻度の品番は予測せず安全在庫の規則で扱う
"""

LEDGER = f"""alias = "{ALIAS}"

[[redaction]]
id = "R-001"
target = "サンプル精機"
reason = "identifiable"
action = "replace"
replacement = "中堅の精密部品メーカー"
decision = "adopt"

[[redaction]]
id = "R-002"
target = "150 億円"
reason = "confidential"
action = "generalize"
replacement = "売上 100〜200 億円規模"
decision = "change"
added_by = "owner"

[[redaction]]
id = "R-003"
target = "週次"
reason = "identifiable"
action = "delete"
decision = "skip"
"""


def make_project(tmp_path: Path, lessons: str = LESSONS, ledger: str = LEDGER) -> Path:
    version = tmp_path / VERSION
    version.mkdir(parents=True)
    (version / "lessons.md").write_text(lessons, encoding="utf-8")
    (version / "redactions.toml").write_text(ledger, encoding="utf-8")
    return tmp_path


def publish(project: Path, *extra: str) -> tuple[int, dict]:
    env = os.environ | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [sys.executable, str(PUBLISH), "--version-dir", VERSION, "--stamp", STAMP, *extra],
        cwd=project,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


def rules(result: dict) -> set[tuple[str, str]]:
    return {(v["rule"], v["id"]) for v in result["violations"]}


def outputs(project: Path) -> list[str]:
    folder = project / "9_FinalOutput" / "Sanitized"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_only_the_approved_markdown_is_published(tmp_path):
    """AC-1: 共有先に作られるのは承認済み本文と同じ Markdown 1 件だけで、結果もそれを指す。"""
    project = make_project(tmp_path)
    code, result = publish(project)
    assert code == 0, result
    assert outputs(project) == [f"{STAMP}_{ALIAS}.md"]
    assert result["outputs"] == [f"9_FinalOutput/Sanitized/{STAMP}_{ALIAS}.md"]
    assert "slides" not in result
    assert result["redactions"] == {"adopt": 1, "change": 1, "skip": 1}
    md = (project / "9_FinalOutput/Sanitized" / f"{STAMP}_{ALIAS}.md").read_bytes()
    assert md == (project / VERSION / "lessons.md").read_bytes()  # 改行コードも変えない
    # 判定は版フォルダに残し、台帳の語そのものは書かない
    record = (project / VERSION / "publish-result.json").read_text(encoding="utf-8")
    assert "サンプル精機" not in record and json.loads(record)["ok"] is True


@pytest.mark.parametrize(
    ("lessons", "ledger_alias", "where"),
    [
        (LESSONS.replace("補修部品", "サンプル精機の補修部品"), ALIAS, "md"),
        (LESSONS.replace("6 か月", "売上１５０億円、6 か月"), ALIAS, "md"),
        (LESSONS, "サンプル精機の需要予測", "file_name"),
    ],
)
def test_applied_redaction_left_anywhere_blocks_everything(tmp_path, lessons, ledger_alias, where):
    project = make_project(tmp_path, lessons, LEDGER.replace(f'alias = "{ALIAS}"', f'alias = "{ledger_alias}"'))
    code, result = publish(project)
    assert code == 1
    assert any(v["rule"] == "redaction_left" and where in v["message"] for v in result["violations"])
    assert outputs(project) == []


def test_skipped_redaction_is_the_owners_call(tmp_path):
    """R-003（週次）は見送り。本文に残っていても止めない。"""
    code, result = publish(make_project(tmp_path))
    assert code == 0 and "週次" in LESSONS


def test_subheading_is_checked_with_width_folding(tmp_path):
    """小見出しに残った語も本文として止まる（全角で書いても同じとみなす）。"""
    lessons = LESSONS.replace("## 課題", "## 課題\n### ＳＡＭＰＬＥ－ＰＬＡＮ の移行")
    ledger = LEDGER + (
        '\n[[redaction]]\nid = "R-004"\ntarget = "SAMPLE-PLAN"\nreason = "confidential"\n'
        'action = "generalize"\nreplacement = "生産管理システム"\ndecision = "adopt"\n'
    )
    code, result = publish(make_project(tmp_path, lessons, ledger))
    assert code == 1
    assert {("redaction_left", "R-004")} <= rules(result)
    places = {v["message"] for v in result["violations"] if v["id"] == "R-004"}
    assert any(" md に" in m for m in places)
    assert outputs(tmp_path) == []


@pytest.mark.parametrize("source_dir", ["1_Communication/Minutes", "3_Work", "4_Work", "3_Knowledge"])
def test_source_paths_are_not_exported(tmp_path, source_dir):
    lessons = LESSONS.replace("- 月次の予測", f"- 根拠: {source_dir}/20260902_1400_中間報告.md\n- 月次の予測")
    code, result = publish(make_project(tmp_path, lessons))
    assert code == 1
    assert any(v["rule"] == "no_source_paths" for v in result["violations"])


def test_missing_section_and_bad_vocab_are_format_errors(tmp_path):
    ledger = LEDGER.replace('decision = "adopt"', 'decision = "maybe"')
    code, result = publish(make_project(tmp_path, LESSONS.replace("## 技術上の学び", "## その他"), ledger))
    assert code == 1
    assert {("lessons_format", "技術上の学び"), ("ledger_format", "R-001")} <= rules(result)


@pytest.mark.parametrize(
    "lessons",
    [
        LESSONS.replace("## 本資料の目的", "## 目的"),
        # 2 つの見出しを入れ替える
        LESSONS.replace("## ナレッジサマリー", "\0")
        .replace("## 本資料の目的", "## ナレッジサマリー")
        .replace("\0", "## 本資料の目的"),
        LESSONS.replace("## ナレッジサマリー", "## 概要\n- 前置き\n\n## ナレッジサマリー"),
    ],
    ids=["old-heading", "swapped", "not-right-after-title"],
)
def test_summary_then_purpose_lead_the_report(tmp_path, lessons):
    """AC-1: タイトル直下はナレッジサマリー、その次が本資料の目的でなければ止める。"""
    code, result = publish(make_project(tmp_path, lessons))
    assert code == 1
    assert ("lessons_format", "section_order") in rules(result)
    assert outputs(tmp_path) == []


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        (f"- プロジェクト/仕事名: {ALIAS}\n", "", "プロジェクト/仕事名"),
        ("2026年6月〜2026年11月（6か月）", "", "ナレッジ対象期間"),
        ("精密部品製造業の需要予測・発注", "  ", "対象となる業務領域/顧客業界名"),
    ],
)
def test_summary_needs_three_filled_fields(tmp_path, old, new, field):
    code, result = publish(make_project(tmp_path, LESSONS.replace(old, new)))
    assert code == 1
    assert rules(result) == {("lessons_format", field)}


def test_summary_accepts_full_width_colon(tmp_path):
    lessons = LESSONS.replace("ナレッジ対象期間: ", "ナレッジ対象期間：")
    assert publish(make_project(tmp_path, lessons))[0] == 0


def test_redaction_in_summary_blocks(tmp_path):
    """サニタイズの検査はナレッジサマリーの欄にも及ぶ。"""
    lessons = LESSONS.replace("精密部品製造業", "サンプル精機の")
    code, result = publish(make_project(tmp_path, lessons))
    assert code == 1
    assert ("redaction_left", "R-001") in rules(result)


def test_existing_version_is_kept_and_rerun_needs_a_new_stamp(tmp_path):
    project = make_project(tmp_path)
    assert publish(project)[0] == 0
    before = (project / "9_FinalOutput/Sanitized" / f"{STAMP}_{ALIAS}.md").read_bytes()
    code, result = publish(project)
    assert code == 1
    assert {v["rule"] for v in result["violations"]} == {"no_overwrite"}
    assert (project / "9_FinalOutput/Sanitized" / f"{STAMP}_{ALIAS}.md").read_bytes() == before
    assert (project / VERSION / "publish-result-2.json").is_file()


def test_dry_run_writes_nothing(tmp_path):
    project = make_project(tmp_path)
    code, result = publish(project, "--dry-run")
    assert code == 0 and result["dry_run"] is True and result["outputs"] == []
    assert outputs(project) == []


def test_dry_run_keeps_an_existing_markdown(tmp_path):
    """AC-3: 同名の Markdown があれば dry-run でも止め、既存の中身を変えない。"""
    project = make_project(tmp_path)
    existing = project / "9_FinalOutput/Sanitized" / f"{STAMP}_{ALIAS}.md"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"earlier version")
    code, result = publish(project, "--dry-run")
    assert code == 1
    assert {v["rule"] for v in result["violations"]} == {"no_overwrite"}
    assert existing.read_bytes() == b"earlier version"
    assert outputs(project) == [existing.name]


@pytest.mark.parametrize("alias", ["a/b", "呼称.", "x" * 61])
def test_alias_must_be_a_safe_file_name(tmp_path, alias):
    ledger = LEDGER.replace(f'alias = "{ALIAS}"', f"alias = {json.dumps(alias)}")
    code, result = publish(make_project(tmp_path, ledger=ledger))
    assert code == 1
    assert ("file_name", "alias") in rules(result)


# ---- 図つきの共有版（#3377） ------------------------------------------------------------


def png_bytes(color: tuple[int, int, int] = (30, 90, 160)) -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 36), color).save(buffer, format="PNG")
    return buffer.getvalue()


FIGURE = "![週次の確認の場の流れ](figures/F-001.png)"
ILLUSTRATED = LESSONS.replace("## 技術上の学び", f"{FIGURE}\n\n## 技術上の学び")


def add_figures(project: Path, rows: str, images: dict[str, bytes]) -> None:
    version = project / VERSION
    (version / "figures").mkdir(exist_ok=True)
    for fid, data in images.items():
        (version / "figures" / f"{fid}.png").write_bytes(data)
        (version / "figures" / f"{fid}.original.png").write_bytes(b"private original")
    (version / "figures.toml").write_text(rows, encoding="utf-8")


def figure_row(fid: str, decision: str, data: bytes | None = None) -> str:
    sha = f'sha256 = "{hashlib.sha256(data).hexdigest()}"\n' if data else ""
    return f'[[figure]]\nid = "{fid}"\n{sha}decision = "{decision}"\n\n'


def illustrated_project(tmp_path: Path, lessons: str = ILLUSTRATED) -> tuple[Path, bytes]:
    project = make_project(tmp_path, lessons)
    image = png_bytes()
    add_figures(project, figure_row("F-001", "approve", image), {"F-001": image})
    return project, image


STEM = f"{STAMP}_{ALIAS}"


def test_approved_figure_is_published_with_markdown_in_one_folder(tmp_path):
    """AC-3: 図ありは `{stem}/` に .md と認めた図だけ。相対参照が解決し、バイト列は担当者が見たもの。"""
    project, image = illustrated_project(tmp_path)
    code, result = publish(project)
    assert code == 0, result
    folder = project / "9_FinalOutput/Sanitized" / STEM
    assert outputs(project) == [STEM]
    assert not list((project / VERSION).glob(".publish-*"))  # 組み立てたフォルダは残らない
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert files == [f"{STEM}.md", "figures/F-001.png"]  # 台帳・元画像は出さない
    md = folder / f"{STEM}.md"
    assert md.read_bytes() == (project / VERSION / "lessons.md").read_bytes()
    assert (folder / "figures/F-001.png").read_bytes() == image
    assert result["outputs"] == [
        f"9_FinalOutput/Sanitized/{STEM}/{STEM}.md",
        f"9_FinalOutput/Sanitized/{STEM}/figures/F-001.png",
    ]
    assert result["figures"] == {"approve": 1, "skip": 0}
    record = (project / VERSION / "publish-result.json").read_text(encoding="utf-8")
    assert hashlib.sha256(image).hexdigest() not in record


def test_published_reference_resolves_for_markdown_to_pdf(tmp_path):
    """AC-3/AC-4 の論理部分: 共有版の画像参照は markdown-to-pdf の画像解決でも描ける。"""
    from doggies.services.markdown_pdf import parse_minutes

    project, _ = illustrated_project(tmp_path)
    assert publish(project)[0] == 0
    md = project / "9_FinalOutput/Sanitized" / STEM / f"{STEM}.md"
    parsed = parse_minutes(md.read_text(encoding="utf-8"), image_dirs=(md.parent, project.resolve()))
    assert parsed.images == 1
    assert not [d for d in parsed.degraded if d["kind"] == "image"]


def test_all_skipped_figures_publish_flat_markdown(tmp_path):
    """AC-3: 全件見送りなら従来どおり .md 1 つで、図は出さない。"""
    project = make_project(tmp_path)
    add_figures(project, figure_row("F-001", "skip"), {"F-001": png_bytes()})
    code, result = publish(project)
    assert code == 0, result
    assert outputs(project) == [f"{STEM}.md"]
    assert result["figures"] == {"approve": 0, "skip": 1}


def test_figure_changed_after_review_is_not_published(tmp_path):
    project, _ = illustrated_project(tmp_path)
    (project / VERSION / "figures/F-001.png").write_bytes(png_bytes((200, 0, 0)))
    code, result = publish(project)
    assert code == 1
    assert rules(result) == {("figure_mismatch", "F-001")}
    assert outputs(project) == []


def test_skipped_figure_cannot_be_referenced(tmp_path):
    project = make_project(tmp_path, ILLUSTRATED)
    add_figures(project, figure_row("F-001", "skip"), {"F-001": png_bytes()})
    code, result = publish(project)
    assert code == 1
    assert rules(result) == {("figure_unapproved", "F-001")}


def test_approved_figure_must_be_referenced(tmp_path):
    project, _ = illustrated_project(tmp_path, LESSONS)
    code, result = publish(project)
    assert code == 1
    assert rules(result) == {("figure_unreferenced", "F-001")}


@pytest.mark.parametrize(
    "reference",
    [
        "![x](https://example.com/F-001.png)",
        "![x](/tmp/F-001.png)",
        "![x](../v1/figures/F-001.png)",
        "![x](figures/F-001.original.png)",
        "![x](figures/F-001.jpg)",
        "![x](figures%2FF-001.png)",
        '<img src="figures/F-001.png">',
        'see <img src="figures/F-001.png"> here',
    ],
)
def test_unsafe_image_references_block(tmp_path, reference):
    project, _ = illustrated_project(tmp_path, ILLUSTRATED.replace("## 課題", f"## 課題\n{reference}\n"))
    code, result = publish(project)
    assert code == 1
    assert any(v["rule"] == "figure_ref" for v in result["violations"])
    assert outputs(project) == []


def test_approved_figure_needs_the_reviewed_hash(tmp_path):
    project = make_project(tmp_path, ILLUSTRATED)
    add_figures(project, figure_row("F-001", "approve"), {"F-001": png_bytes()})
    code, result = publish(project)
    assert code == 1
    assert ("figure_ledger", "F-001") in rules(result)


@pytest.mark.parametrize(("illustrated", "existing"), [(True, "md"), (False, "dir"), (True, "dir")])
def test_existing_output_of_either_layout_is_kept(tmp_path, illustrated, existing):
    """既存の共有版は .md でもフォルダでも上書きせず、形の違う版とも衝突させる。"""
    project = illustrated_project(tmp_path)[0] if illustrated else make_project(tmp_path)
    out = project / "9_FinalOutput/Sanitized"
    out.mkdir(parents=True)
    if existing == "md":
        (out / f"{STEM}.md").write_bytes(b"earlier version")
    else:
        (out / STEM).mkdir()
        (out / STEM / "keep.txt").write_bytes(b"earlier version")
    for extra in (("--dry-run",), ()):
        code, result = publish(project, *extra)
        assert code == 1
        assert {v["rule"] for v in result["violations"]} == {"no_overwrite"}
    assert outputs(project) == [f"{STEM}.md" if existing == "md" else STEM]
    kept = out / f"{STEM}.md" if existing == "md" else out / STEM / "keep.txt"
    assert kept.read_bytes() == b"earlier version"
