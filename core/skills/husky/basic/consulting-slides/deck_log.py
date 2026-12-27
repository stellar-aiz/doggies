"""deck_log.py — 実行ログと、スキルの置き場を書き換えない決まり（doggies 内蔵版で足したもの）

生成・検品の入口（rough.render・Deck.save・pptx_edit.save・deck_tools.py render・lint）は、
1 回の実行ごとに 端末の ~/.doggies/logs/projects/{案件}/husky/{日時}-consulting-slides/ へ記録を残す。
止まったときの理由（rhodopsin_unavailable など）もここに残るので、`doggies doctor husky` が読める。
資料の文字や数字は書かない（枚数・画像の数・理由の名前だけ）。
スキルの正本（読み取り専用）へ書こうとして止められたときも、guard() が理由の名前を付けて止める。

doggies の外（素の python）で動かしたときは記録しない（動作は変えない）。
"""
import contextlib
import os
import sys

SKILL = "consulting-slides"
SKILL_VERSION = "5.5-wods"
RENDERER = "rhodopsin"
HERE = os.path.dirname(os.path.abspath(__file__))


def _project_root():
    """cwd から上へ、husky の記録がある projectを探す。無ければ cwd"""
    from pathlib import Path
    from doggies.services.runlog_paths import project_logs

    cwd = os.path.abspath(os.getcwd())
    home = os.path.expanduser("~")
    p = cwd
    while True:
        if p != home and (project_logs(Path(p)) / "husky").is_dir():
            return p
        parent = os.path.dirname(p)
        if parent == p:
            return cwd
        p = parent


class _Run:
    def __init__(self, log):
        self.log = log

    def event(self, stage, **fields):
        """段階ごとの記録。fields は数（slides・images・warnings）と名前（reason など）だけ"""
        if self.log is None:
            return
        try:
            self.log.event_sync("resource", stage=stage, component="consulting_slides", skill=SKILL,
                                skill_version=SKILL_VERSION, renderer=RENDERER, **fields)
        except Exception as e:  # 記録の失敗で資料作りを止めない
            print(f"[deck_log] 記録に失敗した（作業は続ける）：{e}", file=sys.stderr)

    def refuse_existing(self, path, overwrite):
        """成果物の保存先が既にあれば止める（overwrite=True は作り直す前提の物だけ）"""
        if os.path.exists(path) and not overwrite:
            self.stop("output_exists", f"{path} は既に存在するため保存を停止した")

    def stop(self, reason, message):
        """理由を残して止まる（非 0 で終わる）"""
        self.event("stop", reason=reason)
        if self.log is not None:
            with contextlib.suppress(Exception):
                self.log.mark_failed(reason)
        raise SystemExit(f"[ERROR] {message}（理由：{reason}。`doggies doctor husky` でも確かめられる）")


@contextlib.contextmanager
def run():
    """1 回の実行 = 1 つの記録。入れ子（rough.render の中の render など）は外側の記録に書く"""
    try:
        from pathlib import Path
        from doggies.services.runlog import RunLog, current_runlog
    except ImportError:
        yield _Run(None)
        return
    active = current_runlog()
    if active is not None and active.run_kind == "consulting-slides":
        yield _Run(active)
        return
    with contextlib.ExitStack() as stack:
        try:
            log = stack.enter_context(RunLog(cwd=Path(_project_root()), dog="husky", run_kind="consulting-slides"))
        except Exception as e:  # 記録を開けなくても資料作りは止めない
            print(f"[deck_log] 記録を開けなかった（作業は続ける）：{e}", file=sys.stderr)
            log = None
        yield _Run(log)


def _in_skill_dir(path):
    try:
        return path is not None and os.path.commonpath([os.path.abspath(path), HERE]) == HERE
    except ValueError:  # 別ドライブ（Windows）
        return False


@contextlib.contextmanager
def guard():
    """スキルの正本へ書こうとして OS に止められたら、skill_dir_read_only の名前で止める。
    正本を守るのは檻（skills は読み取り専用）で、ここは止まった理由に名前を付けて作業コピーへ案内するだけ"""
    try:
        yield
    except PermissionError as e:
        if not _in_skill_dir(e.filename):
            raise
        with run() as r:
            r.stop("skill_dir_read_only",
                   f"スキルの正本（{HERE}）は書き換えられない。"
                   "work start name -- テンプレート で作業フォルダと版を決め、"
                   "返った版の下の consulting-slides/ へスキルのフォルダを project 内へ写し、"
                   "写したフォルダのスクリプトで実行する（SKILL.md「テンプレートを替えるとき」）")
