"""内蔵 skill consulting-slides（#2890）: 選択、実行ログ、上書き防止、正本の保護。"""

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

import pytest

from doggies import assets
from doggies.commands.husky import doctor, preflight
from doggies.commands.husky import chat
from doggies.services import husky_rhodopsin
from doggies.services.runlog import RunLog

NAME = preflight.CONSULTING_SKILL_NAME
SKILL = assets.SKILLS_DIR / "husky" / "basic" / NAME


@pytest.fixture(autouse=True)
def isolate_host_shims(monkeypatch):
    from doggies.services import husky_office

    monkeypatch.setattr(husky_office, "ensure_office_shims", lambda: ())


# ---------------------------------------------------------------- 内蔵 skill として届く


def test_builtin_leaf_is_declared_and_named_like_its_dir():
    assert NAME in assets.declared_skill_names("husky-chat")
    head = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
    assert f"\nname: {NAME}\n" in head
    assert not (SKILL / "bin").exists(), "rhodopsin は doggies が供給する（#2900）。skill に同梱しない"


def test_skill_docs_call_scripts_through_doggies_python():
    """配布ビルドは素の python を持たない。手順書のコマンドは tool exec だけを使う。"""
    for doc in SKILL.rglob("*.md"):
        for line in doc.read_text(encoding="utf-8").splitlines():
            assert "python " not in line.replace("tool exec --python ", ""), f"{doc.name}: {line}"


# ---------------------------------------------------------------- 選択


def test_selection_requires_exact_name_and_delivery(tmp_path):
    assert chat._consulting_selected("/" + NAME + " 資料作成", (NAME,), tmp_path, "session")
    assert not chat._consulting_selected("/" + NAME + " 資料作成", (), tmp_path, "session")
    assert not chat._consulting_selected("/another:skill", (NAME,), tmp_path, "session")
    assert not chat._consulting_selected("/" + NAME + "extra", (NAME,), tmp_path, "session")


def test_selection_follows_only_same_chat_and_latest_command(tmp_path, monkeypatch):
    from doggies.commands.husky import journal

    turns = [{"session_key": "mine", "prompt": "/" + NAME}, {"session_key": "other", "prompt": "/other:skill"}]
    monkeypatch.setattr(
        journal, "chat_turns", lambda _: {k: [t for t in turns if t["session_key"] == k] for k in ("mine", "other")}
    )
    assert chat._consulting_selected("ok", (NAME,), tmp_path, "mine")
    assert not chat._consulting_selected("ok", (NAME,), tmp_path, "unrelated")
    turns.append({"session_key": "mine", "prompt": "/other:skill"})
    assert not chat._consulting_selected("ok", (NAME,), tmp_path, "mine")


# ---------------------------------------------------------------- doctor


def test_doctor_reads_identity_phases_and_named_failure(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(husky_rhodopsin, "rhodopsin_unavailable_reason", lambda: "not_built")
    with RunLog(cwd=tmp_path, dog="husky", run_kind="consulting-slides") as log:
        log.event_sync(
            "resource", stage="validate", component="consulting_slides", skill=NAME, skill_version="5.5-wods",
            renderer="rhodopsin", warnings=2, errors=0, customer_text="do not copy",
        )  # fmt: skip
        log.event_sync(
            "resource", stage="prepare", component="consulting_slides", rhodopsin_lookup="version_failed",
        )  # fmt: skip
        log.event_sync("resource", stage="stop", component="consulting_slides", reason="rhodopsin_unavailable")
        log.mark_failed("rhodopsin_unavailable")
    assert doctor.run_doctor(str(tmp_path), json_output=True) == 1
    raw = capsys.readouterr().out
    assert "do not copy" not in raw
    result = json.loads(raw)["runs"][0]["consulting_slides"]
    assert result["skill_version"] == "5.5-wods" and result["renderer"] == "rhodopsin"
    assert result["reason"] == "rhodopsin_unavailable" and result["rhodopsin_now"] == "not_built"
    assert "make rhodopsin" in result["rhodopsin_hint"]  # 直し方も doctor husky だけで分かる
    assert result["rhodopsin_lookup"] == "version_failed"
    assert result["phases"][0]["errors"] == 0 and result["phases"][-1]["stage"] == "stop"


# ---------------------------------------------------------------- スキルのスクリプト（doggies の python で実行）


def _project(tmp_path):
    project = tmp_path / "project"
    (project / ".doggies" / "logs" / "husky").mkdir(parents=True)
    return project


def _run(project, script, *args, path=None, skill=SKILL):
    env = {
        **os.environ,
        "PATH": path if path is not None else os.environ["PATH"],
        "MPLBACKEND": "Agg",
        "PYTHONDONTWRITEBYTECODE": "1",
        # 本番（doggies tool exec）は CLI が stdout を UTF-8 にしてから動かす。Windows の既定（cp932）にしない。
        "PYTHONIOENCODING": "utf-8",
    }
    return subprocess.run(
        [sys.executable, str(skill / script), *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )


def _events(project):
    runs = sorted((project / ".doggies" / "logs" / "husky").glob("*-consulting-slides*"))
    records = [
        json.loads(line) for run in runs for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return [r for r in records if r["event"] == "resource"]


def test_render_without_rhodopsin_stops_and_names_the_reason(tmp_path):
    project = _project(tmp_path)
    shutil.copy(SKILL / "sample" / "deck_v2.pptx", project)
    result = _run(project, "deck_tools.py", "render", "deck_v2.pptx", "render", path=os.path.dirname(sys.executable))
    assert result.returncode != 0
    assert "rhodopsin_unavailable" in result.stderr
    assert not list((project / "render").glob("slide-*.jpg")), "画像を飛ばして続けない"
    [stop] = [e for e in _events(project) if e["stage"] == "stop"]
    assert stop["payload"]["reason"] == "rhodopsin_unavailable"
    [prepare] = [e for e in _events(project) if e["stage"] == "prepare"]
    assert prepare["payload"]["rhodopsin_lookup"] == "not_on_path"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX の shell script で動かない rhodopsin を作る")
def test_render_with_a_broken_rhodopsin_records_the_lookup(tmp_path):
    project = _project(tmp_path)
    shutil.copy(SKILL / "sample" / "deck_v2.pptx", project)
    fake = tmp_path / "bin" / "rhodopsin"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    fake.chmod(0o755)
    path = os.pathsep.join([str(fake.parent), os.path.dirname(sys.executable)])
    result = _run(project, "deck_tools.py", "render", "deck_v2.pptx", "render", path=path)
    assert result.returncode != 0 and "rhodopsin_unavailable" in result.stderr
    [prepare] = [e for e in _events(project) if e["stage"] == "prepare"]
    assert prepare["payload"]["rhodopsin_lookup"] == "version_failed"


def test_lint_records_validate_counts(tmp_path):
    project = _project(tmp_path)
    shutil.copy(SKILL / "sample" / "deck_v2.pptx", project)
    assert _run(project, "deck_tools.py", "lint", "deck_v2.pptx").returncode == 0
    [validate] = _events(project)
    assert validate["stage"] == "validate" and validate["payload"]["skill"] == NAME
    assert isinstance(validate["payload"]["warnings"], int)


_BUILD = """
import sys
sys.path.insert(0, {kit!r})
import slide_kit as sk
d = sk.Deck()
d.add("message_only", tracker="確認", message="既存の資料は上書きしない", source="出所：テスト")
d.save("deck.pptx")
"""


def _last_view(pptx):
    with zipfile.ZipFile(pptx) as z:
        m = re.search(rb'<p:viewPr\b[^>]*?\blastView="([^"]*)"', z.read("ppt/viewProps.xml"))
    assert m, f"{pptx}: viewProps.xml に lastView が無い"
    return m.group(1)


def test_deck_save_refuses_existing_output(tmp_path):
    project = _project(tmp_path)
    (project / "build.py").write_text(_BUILD.format(kit=str(SKILL)), encoding="utf-8")
    assert _run(project, "../project/build.py", skill=project).returncode == 0
    # テンプレートはマスター表示を記録している。新規資料は標準表示で開く（#3426）
    assert _last_view(SKILL / "01_template.pptx") == b"sldMasterView"
    assert _last_view(project / "deck.pptx") == b"sldView"
    before = (project / "deck.pptx").read_bytes()
    again = _run(project, "../project/build.py", skill=project)
    assert again.returncode != 0 and "output_exists" in again.stderr
    assert (project / "deck.pptx").read_bytes() == before
    assert [e["stage"] for e in _events(project)] == ["publish", "stop"]


_EDIT = """
import sys
sys.path.insert(0, {kit!r})
import pptx_edit as pe
prs = pe.load("deck_v2.pptx")
pe.save(prs, "deck_v2_edit.pptx")
"""


def test_pptx_edit_save_refuses_existing_other_name(tmp_path):
    project = _project(tmp_path)
    shutil.copy(SKILL / "sample" / "deck_v2.pptx", project)
    (project / "edit.py").write_text(_EDIT.format(kit=str(SKILL)), encoding="utf-8")
    assert _run(project, "../project/edit.py", skill=project).returncode == 0
    # 外部 PPTX の編集は元の表示モードを変えない（#3426）
    assert _last_view(project / "deck_v2_edit.pptx") == _last_view(project / "deck_v2.pptx")
    before = (project / "deck_v2_edit.pptx").read_bytes()
    again = _run(project, "../project/edit.py", skill=project)
    assert again.returncode != 0 and "output_exists" in again.stderr
    assert (project / "deck_v2_edit.pptx").read_bytes() == before


def test_rough_deck_is_rebuilt_every_time(tmp_path):
    project = _project(tmp_path)
    shutil.copytree(SKILL / "sample" / "rough", project / "rough", ignore=shutil.ignore_patterns("*.jpg", "*.pptx"))
    for _ in range(2):
        result = _run(project, "rough.py", "build", "rough", "rough/rough.pptx")
        assert result.returncode == 0, result.stderr
    assert (project / "rough" / "rough.pptx").is_file()


def test_rough_render_twice_with_real_rhodopsin(tmp_path):
    """rhodopsin が手元にあるとき（make rhodopsin 済みの開発機）だけ、実際に 2 回描く。"""
    # 手元で走るかは「このチェックアウトが実体を供給できるか」で決める。ホームに残った shim の有無や、
    # shim の参照先（別のチェックアウトで作った実体）には左右されない。
    binary = husky_rhodopsin.rhodopsin_binary_path()
    if binary is None:
        pytest.skip(f"rhodopsin が無い（make rhodopsin 前: {husky_rhodopsin.rhodopsin_missing_reason()}）")
    path = os.pathsep.join([str(binary.parent), os.environ["PATH"]])
    project = _project(tmp_path)
    shutil.copytree(SKILL / "sample" / "rough", project / "rough", ignore=shutil.ignore_patterns("*.jpg", "*.pptx"))
    for _ in range(2):
        result = _run(project, "rough.py", "render", "rough", path=path)
        assert result.returncode == 0, result.stderr
    assert (project / "rough" / "sheet_rough.jpg").is_file()
    stages = [e["stage"] for e in _events(project)]
    assert stages.count("draw") == 2 and "stop" not in stages
    found = [e["payload"] for e in _events(project) if e["stage"] == "prepare"]
    assert {e["rhodopsin_lookup"] for e in found} == {"found"}


def _read_only_copy(tmp_path):
    """檻の中の正本と同じく書けない写し（skills(ro) の代わりに書き込み権を落とす）。"""
    leaf = tmp_path / "skills" / NAME
    shutil.copytree(SKILL, leaf, ignore=shutil.ignore_patterns("sample", "icons", "patterns_src"))
    for path in [leaf, *leaf.rglob("*")]:
        path.chmod(0o555 if path.is_dir() else 0o444)
    return leaf


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX の書き込み権で読み取り専用を作る")
def test_adopt_into_read_only_skill_stops_with_a_name(tmp_path):
    project = _project(tmp_path)
    leaf = _read_only_copy(tmp_path)
    before = (leaf / "01_template.pptx").read_bytes()
    try:
        result = _run(project, "deck_tools.py", "adopt", str(SKILL / "sample" / "deck_v2.pptx"), skill=leaf)
    finally:
        for path in [leaf, *leaf.rglob("*")]:
            path.chmod(0o755 if path.is_dir() else 0o644)
    assert result.returncode != 0 and "skill_dir_read_only" in result.stderr
    assert "project 内へ写し" in result.stderr
    assert (leaf / "01_template.pptx").read_bytes() == before
    [stop] = _events(project)
    assert stop["payload"]["reason"] == "skill_dir_read_only"


def test_work_copy_may_adopt(tmp_path):
    project = _project(tmp_path)
    work = project / "3_Work" / "consulting-slides"
    shutil.copytree(SKILL, work, ignore=shutil.ignore_patterns("sample", "icons", "patterns_src"))
    result = _run(project, "deck_tools.py", "adopt", str(SKILL / "sample" / "deck_v2.pptx"), skill=work)
    assert result.returncode == 0, result.stderr
    assert f"template -> {work / '01_template.pptx'}" in result.stdout
