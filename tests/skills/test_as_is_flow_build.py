"""as-is-flow 同梱ツールチェインの回帰テスト（#1854）。

scripts/ 配下は約 3,200 行のレイアウトエンジンだが、移行時の正しさは移行前の出力との
バイト一致（一回きりの手動検証）でしか確かめられていなかった。ここでは repo 内の
資産（skeleton / examples）だけで再現できる性質を CI に固定する：雛形がビルドで
通ること・出力が決定論的であること・不変則ゲートが実際に非ゼロ終了で成果物を
止めること。lib/ は import 時に正本を読む設計なので、in-process ではなく
subprocess で叩く（実行経路も本番と同じになる）。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "as-is-flow"
BUILD = SKILL_DIR / "scripts" / "build.py"
INIT_FLOW = SKILL_DIR / "scripts" / "init_flow.py"
SKELETON = SKILL_DIR / "assets" / "skeleton" / "src"
EXAMPLES = SKILL_DIR / "assets" / "examples" / "flows"

OUT_NAME = "現状業務フロー_BPMN.html"


def _copy_skeleton(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    shutil.copytree(SKELETON, src)
    return src


def _build(src: Path, out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BUILD), "--src", str(src), "--out", str(out)],
        capture_output=True,
        text=True,
    )


def test_skeleton_builds_green(tmp_path: Path) -> None:
    """雛形はそのままビルドが通り、読み取り専用の HTML が出る（AC-3 の固定化）。"""
    src = _copy_skeleton(tmp_path)
    out = tmp_path / OUT_NAME
    r = _build(src, out)
    assert r.returncode == 0, r.stderr
    assert out.exists()
    assert not out.stat().st_mode & stat.S_IWUSR, "生成物は chmod 444 のはず"
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!-- 生成物。")
    # 雛形の構成：章 6 + L2 10 + ②連携図 1 = 17 ページ、図 5 枚（凡例 2・マップ 1・② 1・③ 1）
    assert html.count("class='view'") == 17
    assert html.count("<svg") == 5
    assert "{{" not in html, "未解決のプレースホルダが残っている"


def test_build_is_deterministic(tmp_path: Path) -> None:
    """同じ src からのビルドはバイト一致する（compare.py と --verify の前提）。"""
    src = _copy_skeleton(tmp_path)
    a, b = tmp_path / "a.html", tmp_path / "b.html"
    assert _build(src, a).returncode == 0
    assert _build(src, b).returncode == 0
    assert a.read_bytes() == b.read_bytes()


@pytest.mark.parametrize(
    ("example", "target"),
    [
        ("f-single-lane", "f-example"),
        ("f-rework", "f-example"),
        ("c-multi-party", "c-example"),
    ],
)
def test_examples_build_green(tmp_path: Path, example: str, target: str) -> None:
    """examples/flows/ の実例は、雛形に差し替えても 18 不変則を通る。"""
    src = _copy_skeleton(tmp_path)
    (src / "flows" / f"{target}.toml").write_text(
        (EXAMPLES / f"{example}.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    r = _build(src, tmp_path / OUT_NAME)
    assert r.returncode == 0, r.stderr


def test_coordinate_declaration_is_rejected(tmp_path: Path) -> None:
    """flows/*.toml に座標を書くと止まり、HTML は出ない（AC-6 の固定化）。"""
    src = _copy_skeleton(tmp_path)
    flow = src / "flows" / "f-example.toml"
    flow.write_text(
        flow.read_text(encoding="utf-8").replace('{id="t1",', '{id="t1", cx=100,', 1),
        encoding="utf-8",
    )
    out = tmp_path / OUT_NAME
    r = _build(src, out)
    assert r.returncode != 0
    assert "座標を書いてはいけない" in r.stderr
    assert not out.exists()


def test_gap_l2_with_fig_is_rejected(tmp_path: Path) -> None:
    """未ヒアリングの L2 に fig が残っていると不変則 [5] で止まる（AC-7 の固定化）。"""
    src = _copy_skeleton(tmp_path)
    data = src / "data.toml"
    text = data.read_text(encoding="utf-8")
    assert '\n  state = "gap"\n' in text
    data.write_text(
        text.replace('\n  state = "gap"\n', '\n  state = "gap"\n  fig = "f-example"\n', 1),
        encoding="utf-8",
    )
    out = tmp_path / OUT_NAME
    r = _build(src, out)
    assert r.returncode != 0
    assert "[5]" in r.stderr
    assert not out.exists()


_DOC_GAP = """
[[gap]]
id = "G-99"
figs = []
procs = []
state = "open"
text = "本書全体に掛かる課題。"
need = "次回ヒアリングで確認する。"
"""


def test_untargeted_gap_requires_doc_scope(tmp_path: Path) -> None:
    """何も指さない残課題は不変則 [17] で止まり、scope = "doc" の宣言で通る。

    通った場合、台帳の「対象」欄には「本書全体」と出る（pages.ledger の挙動と
    validator の免除条件が同じ概念を指していることの確認）。
    """
    src = _copy_skeleton(tmp_path)
    data = src / "data.toml"
    original = data.read_text(encoding="utf-8")

    data.write_text(original + _DOC_GAP, encoding="utf-8")
    out = tmp_path / OUT_NAME
    r = _build(src, out)
    assert r.returncode != 0
    assert "[17]" in r.stderr and "G-99" in r.stderr
    assert not out.exists()

    data.write_text(original + _DOC_GAP + 'scope = "doc"\n', encoding="utf-8")
    r = _build(src, out)
    assert r.returncode == 0, r.stderr
    assert "本書全体" in out.read_text(encoding="utf-8")


# ---- #3307: init_flow.py の版の用意と、前の作業から始める --from -------------------------


def _snapshot(root: Path) -> dict[str, str]:
    """フォルダの中のパスと内容のハッシュ。フォルダ自体も載せる（何も増えていないことを見る）。"""
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "<dir>"
        for p in sorted(root.rglob("*"))
    }


def _init_flow(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-I", str(INIT_FLOW), *args], capture_output=True, text=True)


def _previous_flow_work(tmp_path: Path) -> Path:
    """版 v1・v2 を持つ業務フローの作業フォルダ。v2/src は v1 と違い、読み取り専用のファイルを含む。"""
    work = tmp_path / "3_Work" / "20261101_0900_現状業務フロー"
    assert _init_flow("--work-dir", str(work)).returncode == 0
    assert _init_flow("--work-dir", str(work)).returncode == 0
    data = work / "v2" / "src" / "data.toml"
    data.write_text(data.read_text(encoding="utf-8") + "\n# v2 で足した行\n", encoding="utf-8")
    data.chmod(stat.S_IREAD)
    return work


def test_init_flow_without_from_creates_v1_then_copies_the_latest(tmp_path: Path) -> None:
    """AC-6: --from なしは今までどおり。版が無ければ雛形から v1、あれば最大の版の src/ を複製して v{n+1}。"""
    work = tmp_path / "3_Work" / "20261116_0900_現状業務フロー"
    assert _init_flow("--work-dir", str(work)).returncode == 0
    assert _snapshot(work / "v1" / "src") == _snapshot(SKELETON)
    (work / "v1" / "src" / "data.toml").write_text("# v1 を直した\n", encoding="utf-8")
    r = _init_flow("--work-dir", str(work))
    assert r.returncode == 0, r.stderr
    assert _snapshot(work / "v2" / "src") == _snapshot(work / "v1" / "src")


def test_init_flow_from_previous_work_starts_v1(tmp_path: Path) -> None:
    """AC-4: --from の最大の版の src/ が新しい作業フォルダの v1/src に入り、書き込めて、前の作業は変わらない。"""
    a = _previous_flow_work(tmp_path)
    b = tmp_path / "3_Work" / "20261116_0900_現状業務フロー"
    before = _snapshot(a)
    r = _init_flow("--work-dir", str(b), "--from", str(a))
    assert r.returncode == 0, r.stderr
    assert _snapshot(a) == before
    assert _snapshot(b / "v1" / "src") == _snapshot(a / "v2" / "src")
    assert sorted(p.name for p in b.iterdir()) == ["v1"]
    assert all(os.access(p, os.W_OK) for p in (b / "v1" / "src").rglob("*") if p.is_file())


@pytest.mark.parametrize("case", ["work_dir_has_versions", "missing_from", "from_without_versions", "same_as_work_dir"])
def test_init_flow_from_refuses_and_writes_nothing(tmp_path: Path, case: str) -> None:
    """AC-5: 指定の誤りでは 0 以外で終わって理由を出し、どちらのフォルダにも書かない。"""
    a = _previous_flow_work(tmp_path)
    b = tmp_path / "3_Work" / "20261116_0900_現状業務フロー"
    if case == "work_dir_has_versions":
        (b / "v1").mkdir(parents=True)
        source_dir, reason = a, "版が既にある"
    elif case == "missing_from":
        source_dir, reason = tmp_path / "3_Work" / "無い", "前の作業フォルダが無い"
    elif case == "from_without_versions":
        source_dir, reason = tmp_path / "3_Work" / "20261101_0800_版なし", "版（v{数字}）が無い"
        source_dir.mkdir()
    else:
        b, source_dir, reason = a, a, "同じフォルダ"
    before = (_snapshot(a), _snapshot(b), _snapshot(source_dir))
    b_existed = b.exists()
    r = _init_flow("--work-dir", str(b), "--from", str(source_dir))
    assert r.returncode != 0
    assert reason in r.stderr
    assert (_snapshot(a), _snapshot(b), _snapshot(source_dir)) == before
    assert b.exists() == b_existed


def test_skill_md_leaves_the_folder_to_husky_rule_and_passes_from() -> None:
    """AC-7: 反映を無条件に同じ作業フォルダへ入れず、Husky の規則を指し、新しいフォルダでは --from を渡す。"""
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "同じ作業フォルダを使い" not in text
    assert "「作業の置き場と版」" in text
    assert "--from <前の作業フォルダ>" in text
    step6 = text.split("## Step 6", 1)[1]
    assert "前の作業フォルダの最新の版" in step6
