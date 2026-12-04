"""会議の図解 HTML の検査と保存（#2540）。"""

import re
from pathlib import Path

import pytest

from doggies.domain.shepherd.events import PostMeetingStepFailed, PostMeetingStepStarted
from doggies.domain.shepherd.meeting_diagram import (
    EVENT_HANDLER_ATTRIBUTE,
    EXTERNAL_REFERENCE,
    FIGURE_COUNT,
    FORBIDDEN_TAG,
    NOT_HTML_DOCUMENT,
    CONTENT_SECURITY_POLICY,
    check_meeting_diagram,
    meeting_diagram_path,
    save_meeting_diagram,
)
from tests.link_fixtures import make_dir_link, make_symlink

REFERENCES = Path(__file__).resolve().parents[3] / "core/skills/shepherd/basic/post-meeting/meeting-diagram/references"
STEM = "20261013_1500_社内打合せ"


def _doc(body: str = '<figure class="fig" id="f1"><svg viewBox="0 0 10 10"></svg></figure>', head: str = "") -> str:
    return f'<!doctype html>\n<html lang="ja">\n<head><meta charset="utf-8">{head}</head>\n<body>{body}</body>\n</html>'


def _figures(n: int) -> str:
    return "".join(f'<figure class="fig" id="f{i}"></figure>' for i in range(n))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    minutes_dir = tmp_path / "1_Communication" / "Minutes"
    minutes_dir.mkdir(parents=True)
    (minutes_dir / f"{STEM}.md").write_text("# 社内打合せ\n", encoding="utf-8")
    return tmp_path


class TestCheck:
    def test_valid_document_passes(self):
        html, violations = check_meeting_diagram(_doc())
        assert violations == ()
        assert html.startswith("<!doctype html>")

    def test_code_fence_is_stripped(self):
        html, violations = check_meeting_diagram(f"```html\n{_doc()}\n```")
        assert violations == ()
        assert "```" not in html

    @pytest.mark.parametrize(
        "response",
        [
            "以下が図解です。\n" + _doc(),
            _doc() + "\n以上です。",
            "# 議事録\n- 決定",
            _doc() + _doc(),
        ],
    )
    def test_not_a_single_html_document(self, response):
        assert NOT_HTML_DOCUMENT in check_meeting_diagram(response)[1]

    @pytest.mark.parametrize(
        ("response", "expected"),
        [
            (_doc(head="<script>alert(1)</script>"), FORBIDDEN_TAG),
            (_doc(head='<link rel="stylesheet" href="https://example.com/a.css">'), FORBIDDEN_TAG),
            (_doc(head='<meta http-equiv="refresh" content="0;url=https://example.com">'), FORBIDDEN_TAG),
            (_doc(body='<iframe></iframe><figure class="fig"></figure>'), FORBIDDEN_TAG),
            (
                _doc(
                    body='<figure class="fig"><svg><a><animate attributeName="href" to="https://e.com"/></a></svg></figure>'
                ),
                FORBIDDEN_TAG,
            ),
            (_doc(body='<figure class="fig"><svg><foreignObject></foreignObject></svg></figure>'), FORBIDDEN_TAG),
            (_doc(body='<figure class="fig" onclick="x()"></figure>'), EVENT_HANDLER_ATTRIBUTE),
            (_doc(body='<svg><rect onload="x()"/></svg><figure class="fig"></figure>'), EVENT_HANDLER_ATTRIBUTE),
            (_doc(body='<a href="https://example.com">x</a><figure class="fig"></figure>'), EXTERNAL_REFERENCE),
            (_doc(body='<img src="//example.com/a.png"><figure class="fig"></figure>'), EXTERNAL_REFERENCE),
            (_doc(body='<img src="local.png"><figure class="fig"></figure>'), EXTERNAL_REFERENCE),
            (_doc(head="<style>body{background:url(https://example.com/a.png)}</style>"), EXTERNAL_REFERENCE),
            (_doc(head='<style>@import "x.css";</style>'), EXTERNAL_REFERENCE),
            (_doc(body='<figure class="fig" style="background:url(//e.com/a)"></figure>'), EXTERNAL_REFERENCE),
            (_doc(body=""), FIGURE_COUNT),
            (_doc(body=_figures(8)), FIGURE_COUNT),
        ],
    )
    def test_each_rule_reports_its_name(self, response, expected):
        assert expected in check_meeting_diagram(response)[1]

    def test_in_page_references_pass(self):
        body = (
            '<figure class="fig" id="f1"><svg><defs><marker id="f1-ah"></marker></defs>'
            '<path marker-end="url(#f1-ah)"/><a href="#f1">x</a></svg></figure>'
        )
        assert check_meeting_diagram(_doc(body=body))[1] == ()

    def test_saved_html_carries_host_content_security_policy(self):
        """検査の近似をすり抜けた書き方でも、script と外部読み込みはブラウザが止める。"""
        html, violations = check_meeting_diagram(_doc())
        assert violations == ()
        assert "Content-Security-Policy" in html
        assert html.index("Content-Security-Policy") < html.index("<body>")
        assert "default-src 'none'" in html

    @pytest.mark.parametrize(
        "decoy",
        ["<!-- <head> -->", "<!-- <html><head> -->"],
    )
    def test_csp_cannot_be_pushed_into_a_comment(self, decoy):
        """``<head>`` を探して差し込むと、手前のコメント内の ``<head>`` に釣られて CSP が効かなくなる。"""
        response = _doc().replace("<html", decoy + "<html", 1)
        html, violations = check_meeting_diagram(response)
        assert violations == ()
        # CSP は doctype の直後にあり、LLM が書いたもの（コメント含む）より前に来る。
        assert html.startswith("<!doctype html>" + CONTENT_SECURITY_POLICY)

    def test_seven_figures_pass(self):
        assert check_meeting_diagram(_doc(body=_figures(7)))[1] == ()


class TestReferencesPass:
    """AC-7: skill の template と全部品は検査を通る（正しい図解を検査が落とさない）。"""

    def test_template_passes(self):
        assert check_meeting_diagram((REFERENCES / "template.html").read_text(encoding="utf-8"))[1] == ()

    def test_every_part_passes_inside_the_template(self):
        template = (REFERENCES / "template.html").read_text(encoding="utf-8")
        parts_html = (REFERENCES / "parts.html").read_text(encoding="utf-8")
        figure_re = re.compile(r'<figure class="fig".*?</figure>', re.DOTALL)
        parts = figure_re.findall(parts_html)
        styles = "".join(re.findall(r"<style>.*?</style>", parts_html, re.DOTALL))
        assert len(parts) == 16
        for part in parts:
            doc = figure_re.sub(lambda _m, part=part: part, template, count=1).replace("</head>", styles + "</head>")
            assert check_meeting_diagram(doc)[1] == (), part[:60]


class TestPath:
    def test_same_stem_as_minutes(self, project):
        minutes = project / "1_Communication" / "Minutes" / f"{STEM}.md"
        assert meeting_diagram_path(minutes, project) == (
            project.resolve() / "1_Communication" / "Materials" / STEM / f"{STEM}.html"
        )

    def test_minutes_outside_minutes_dir_is_refused(self, project):
        stray = project / "elsewhere.md"
        stray.write_text("# x\n", encoding="utf-8")
        assert meeting_diagram_path(stray, project) is None
        assert meeting_diagram_path(project / "1_Communication" / "Minutes" / "missing.md", project) is None


class TestSave:
    def _minutes(self, project: Path) -> Path:
        return project / "1_Communication" / "Minutes" / f"{STEM}.md"

    def _target(self, project: Path) -> Path:
        return project.resolve() / "1_Communication" / "Materials" / STEM / f"{STEM}.html"

    def test_writes_into_new_folder(self, project):
        events = save_meeting_diagram(_doc(), self._minutes(project), project)
        assert events == [PostMeetingStepStarted("meeting_diagram")]
        assert self._target(project).read_text(encoding="utf-8").startswith("<!doctype html>")

    def test_existing_folder_and_user_files_are_left_alone(self, project):
        """AC-3: 既存のフォルダと利用者のファイルはそのまま。"""
        folder = project / "1_Communication" / "Materials" / STEM
        folder.mkdir(parents=True)
        user_file = folder / "資料.pptx"
        user_file.write_bytes(b"pptx")
        before = user_file.stat().st_mtime_ns

        events = save_meeting_diagram(_doc(), self._minutes(project), project)

        assert events == [PostMeetingStepStarted("meeting_diagram")]
        assert user_file.read_bytes() == b"pptx"
        assert user_file.stat().st_mtime_ns == before
        assert self._target(project).is_file()

    def test_same_session_rerun_overwrites(self, project):
        """AC-4: 同じ議事録パスへの再実行は図解も同じパスを上書きする。"""
        save_meeting_diagram(_doc(), self._minutes(project), project)
        save_meeting_diagram(_doc(body=_figures(2)), self._minutes(project), project)
        assert self._target(project).read_text(encoding="utf-8").count('class="fig"') == 2

    def test_other_session_does_not_touch_previous_diagram(self, project):
        save_meeting_diagram(_doc(), self._minutes(project), project)
        other = project / "1_Communication" / "Minutes" / "20261013_1600_別会議.md"
        other.write_text("# 別会議\n", encoding="utf-8")
        save_meeting_diagram(_doc(body=_figures(3)), other, project)
        assert self._target(project).read_text(encoding="utf-8").count('class="fig"') == 1

    def test_rejected_response_is_not_written(self, project):
        """AC-5: 検査に通らなければ書かず、外れた項目の名前を返す。"""
        events = save_meeting_diagram(_doc(head="<script></script>"), self._minutes(project), project)
        assert events[0] == PostMeetingStepStarted("meeting_diagram")
        failed = events[1]
        assert isinstance(failed, PostMeetingStepFailed)
        assert failed.step == "meeting_diagram"
        assert "forbidden_tag" in failed.error
        assert not (project / "1_Communication" / "Materials").exists()

    def test_minutes_outside_minutes_dir_is_not_written(self, project):
        stray = project / "elsewhere.md"
        stray.write_text("# x\n", encoding="utf-8")
        events = save_meeting_diagram(_doc(), stray, project)
        assert isinstance(events[-1], PostMeetingStepFailed)
        assert not (project / "1_Communication" / "Materials").exists()

    @pytest.mark.parametrize("link", ["materials", "folder", "file"])
    def test_link_in_target_path_is_refused(self, project, tmp_path_factory, monkeypatch, link):
        """project は confined 子が書けるので、置かれたリンクで host の書き込みを外へ向けさせない。

        フォルダのリンクは Windows ではジャンクションで作る（権限なしで作れるので、守る相手もそれ。#3023）。
        """
        outside = tmp_path_factory.mktemp("outside")
        materials = project / "1_Communication" / "Materials"
        if link == "materials":
            make_dir_link(materials, outside)
        elif link == "folder":
            materials.mkdir()
            make_dir_link(materials / STEM, outside)
        else:
            (materials / STEM).mkdir(parents=True)
            make_symlink(materials / STEM / f"{STEM}.html", outside / "victim.html")
        recorded: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            "doggies.domain.shepherd.meeting_diagram._record_runlog",
            lambda name, **payload: recorded.append((name, payload)),
        )

        events = save_meeting_diagram(_doc(), self._minutes(project), project)

        assert isinstance(events[-1], PostMeetingStepFailed)
        assert list(outside.iterdir()) == []
        assert recorded[-1][0] == "meeting_diagram_rejected"
        assert recorded[-1][1]["violations"] == ["unsafe_target_path"]

    def test_write_failure_is_soft(self, project, monkeypatch):
        import os

        def _boom(*args, **kwargs):
            raise PermissionError("read-only")

        monkeypatch.setattr(os, "open", _boom)
        events = save_meeting_diagram(_doc(), self._minutes(project), project)
        assert isinstance(events[-1], PostMeetingStepFailed)
        assert "read-only" in events[-1].error
