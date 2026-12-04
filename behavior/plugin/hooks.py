"""pytest への差し込み（#3449）。``behavior/conftest.py`` が読み込む。

- 並列（``-n0`` 以外）で流されたら、scenario を実行せずに止める（再生デバイスなど PC に 1 つしかないものを使うため）
- scenario の状態を ``status.classify`` で 5 つに分け、終わるたびに ``result.json`` を書き直す
- 実行全体の終了コードを ``status.exit_code`` で上書きする（pytest 自身の中断・エラーのときは上書きしない）
- ``--collect-only`` では結果フォルダを作らず、終了コードも変えない

step から使う fixture は 2 つ。``work_dir`` は scenario ごとの作業フォルダ（結果フォルダの ``work/`` の下）、
``detail`` は ``result.json`` の scenario の ``detail`` に載せる dict（合否に使わない記録値は ``metrics`` に
数値で書く）。
"""

from __future__ import annotations

import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from behavior.plugin import report, status

__all__ = [
    "detail",
    "pytest_addoption",
    "pytest_configure",
    "pytest_runtest_makereport",
    "pytest_sessionfinish",
    "pytest_sessionstart",
    "pytest_terminal_summary",
    "work_dir",
]

_BEHAVIOR_ROOT = Path(__file__).resolve().parents[1]
_TAG_RE = re.compile(r"(?<!\S)@([A-Za-z_][A-Za-z0-9_]*)")
_RESULT = pytest.StashKey[dict[str, Any]]()
_TAGS = pytest.StashKey[frozenset[str]]()
_ENTRY = pytest.StashKey[dict[str, Any]]()
#: pytest がここまで進めた回だけ、終了コードを scenario の状態から決め直す
_OVERRIDABLE = (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.NO_TESTS_COLLECTED)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--behavior-out",
        default=None,
        help="結果フォルダを作る場所（既定: 一時フォルダの doggies-behavior）",
    )


def _feature_tags() -> frozenset[str]:
    """``.feature`` に書かれたタグ。marker として登録し、``result.json`` に scenario のタグとして残す。"""
    tags: set[str] = set()
    for path in _BEHAVIOR_ROOT.rglob("*.feature"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("@"):
                tags.update(_TAG_RE.findall(line))
    return frozenset(tags)


def pytest_configure(config: pytest.Config) -> None:
    if hasattr(config, "workerinput"):
        return
    if getattr(config.option, "numprocesses", None):
        raise pytest.UsageError(
            "behavior/ の試験は直列で流す（再生デバイスなど PC に 1 つしかないものを使うため）。-n0 を付けて流し直す"
        )
    tags = _feature_tags()
    config.stash[_TAGS] = tags
    for tag in sorted(tags):
        config.addinivalue_line("markers", f"{tag}: .feature のタグ")


def _suite(config: pytest.Config) -> str:
    """何を流したか（引数のフォルダと ``-m`` / ``-k``）。前回の結果を選ぶときの鍵になる。"""
    parts = [str(Path(a).as_posix()).rstrip("/") for a in config.args]
    if config.option.markexpr:
        parts.append(f"-m {config.option.markexpr}")
    if config.option.keyword:
        parts.append(f"-k {config.option.keyword}")
    return " ".join(parts) or "all"


def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    if config.option.collectonly or hasattr(config, "workerinput"):
        return
    out_root = Path(config.getoption("--behavior-out") or Path(tempfile.gettempdir()) / "doggies-behavior")
    suite = _suite(config)
    started_at = datetime.now().astimezone()
    label = re.sub(r"[^0-9A-Za-z_]+", "_", suite).strip("_")[:60]
    result_dir = out_root / f"{started_at:%Y%m%d-%H%M%S-%f}-{label}"
    (result_dir / "work").mkdir(parents=True)
    result: dict[str, Any] = {
        "suite": suite,
        "result_dir": str(result_dir),
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": None,
        "exit_code": None,
        "environment": report.environment(),
        "scenarios": {},
    }
    config.stash[_RESULT] = result
    report.write(result)


def _entry(item: pytest.Item) -> dict[str, Any]:
    entry = item.stash.get(_ENTRY, None)
    if entry is None:
        tags = item.config.stash.get(_TAGS, frozenset())
        entry = {
            "status": "pass",
            "reason": None,
            "tags": sorted({m.name for m in item.iter_markers()} & tags),
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "elapsed_s": 0.0,
            "detail": {},
        }
        item.stash[_ENTRY] = entry
    return entry


def result_dir(config: pytest.Config) -> Path | None:
    """この実行の結果フォルダ（``--collect-only`` のときは ``None``）。session の fixture がログを置くのに使う。"""
    result = config.stash.get(_RESULT, None)
    return Path(result["result_dir"]) if result else None


@pytest.fixture
def work_dir(request: pytest.FixtureRequest) -> Path:
    """scenario ごとの作業フォルダ。結果フォルダの ``work/<試験のファイル>/<scenario>`` に作り、試験の後も残す。"""
    result = request.config.stash.get(_RESULT, None)
    base = Path(result["result_dir"]) / "work" if result else Path(tempfile.mkdtemp(prefix="doggies-behavior-"))
    # 鍵は nodeid（同じ題の scenario が別の .feature や OS のフォルダにあっても重ならない）
    path = base.joinpath(*re.split(r"::|/", request.node.nodeid))
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def detail(request: pytest.FixtureRequest) -> dict[str, Any]:
    """``result.json`` の scenario の ``detail``。step が値を書き足す。"""
    return _entry(request.node)["detail"]


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):  # noqa: ANN201
    rep: pytest.TestReport = yield
    result = item.config.stash.get(_RESULT, None)
    if result is None:
        return rep
    entry = _entry(item)
    if not rep.passed and entry["status"] == "pass":  # 最初に起きた問題で決める
        exc = call.excinfo.value if call.excinfo is not None else None
        entry["status"], entry["reason"] = status.classify(rep.outcome, exc)
        if entry["status"] == "error":
            entry["traceback"] = rep.longreprtext[-4000:]
    entry["elapsed_s"] = round(entry["elapsed_s"] + rep.duration, 2)
    if rep.when == "teardown":
        result["scenarios"][item.nodeid] = entry
        report.write(result)
    return rep


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    result = session.config.stash.get(_RESULT, None)
    if result is None:
        return
    if exitstatus not in _OVERRIDABLE:
        # pytest 自身が中断・エラーで止まった回。finished_at を入れず、途中までであることを残す
        result["pytest_exitstatus"] = int(exitstatus)
        report.write(result)
        return
    code = status.exit_code(e["status"] for e in result["scenarios"].values())
    session.exitstatus = code
    result["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    result["exit_code"] = code
    out_root = Path(result["result_dir"]).parent
    result["compared_with_previous"] = report.compare_with_previous(result, report.previous_result(out_root, result))
    report.write(result)


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    result = config.stash.get(_RESULT, None)
    if result is None:
        return
    terminalreporter.section("behavior")
    for name, entry in result["scenarios"].items():
        if entry["status"] != "pass":
            terminalreporter.write_line(f"{entry['status']}: {name} — {entry['reason']}")
    if result.get("finished_at"):
        terminalreporter.write_line(report.summary(result))
    else:
        terminalreporter.write_line(f"途中で止まった（pytest の終了コード {exitstatus}）: {result['result_dir']}")
