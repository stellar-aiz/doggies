"""端末内にある自案件の RunLog だけを、リンクを辿らずに読む。"""

from collections.abc import Iterator
from pathlib import Path

from doggies.paths import is_link
from doggies.services.runlog_paths import project_logs


def project_runs(project: Path, dog: str) -> Iterator[Path]:
    """指定した犬の実行を列挙する。未実行・参照不能なら診断や費用集計に使わない。"""
    try:
        root = project_logs(project) / dog
        if not is_link(root) and root.is_dir():
            for run in root.iterdir():
                if not is_link(run) and run.is_dir():
                    yield run
    except OSError:
        return


def read_run_file(project: Path, dog: str, path: Path) -> str:
    """実行 ID の直接指定で読むときも、犬・実行・ファイルの各段でリンクを拒否する。"""
    root = project_logs(project) / dog
    run = path.parent
    if run.parent != root or run.name == ".." or is_link(root) or is_link(run) or is_link(path):
        raise ValueError("log_outside_project")
    return path.read_text(encoding="utf-8")
