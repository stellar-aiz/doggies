"""``doberman patrol --target data``: 件数の多いフォルダを、中身に即したまとまり（束）で説明する（#3503）。

実 LLM は呼ばない。``data_tags.resolve`` を偽の backend に差し替え、confined の子の中（``IN_CONTAINER_ENV``）として
走らせる。名前・送信元・件名はすべて作り物。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import data_tags, doctor, stages
from doggies.commands.doberman.doctor import _VOCABULARY, run_doctor
from doggies.domain.common.ports import TurnResult
from doggies.domain.doberman import data_tag
from doggies.services import confinement
from tests.commands import doberman_msg

_DATA = Path("2_Data")
_FOLDER = "メール/"
_NEWS = "news@example.com"


def _keys(prompt: str) -> list[str]:
    return re.search(r"返す項目: (.+)\n", prompt)[1].split(", ")  # type: ignore[index]


def _reply(prompt: str) -> dict:
    if "# まとまり\n" in prompt:
        sender = re.search(r"^(?:送信元|名前の型): (.+)$", prompt, flags=re.MULTILINE)[1]  # type: ignore[index]
        return {"summary": f"{sender} のまとまり"}
    if "# フォルダ\n" in prompt:
        return {key: {"summary": "メールのフォルダ", "topic": "メール"}[key] for key in _keys(prompt)}
    return {key: {"kind": "その他", "summary": "1 件の概要"}[key] for key in _keys(prompt)}


class _Fake:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.specs: list[object] = []

    def resolve(self, spec, *, ctx, backend_name):  # noqa: ANN001, ANN201
        assert spec in (stages.DOBERMAN_TAG_DATA, stages.DOBERMAN_TAG_DATA_FOLDER, stages.DOBERMAN_TAG_DATA_BUNDLE)
        self.specs.append(spec)
        return self

    async def __aenter__(self):  # noqa: ANN204
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        return TurnResult(text="", session_id="sess", structured_output=_reply(prompt))

    def count(self, spec: object) -> int:
        return self.specs.count(spec)


def _patrol(project: Path, fake: _Fake, monkeypatch) -> tuple[int, dict]:
    monkeypatch.setattr(data_tags, "resolve", fake.resolve)
    argv = ["doberman", "patrol", str(project), "--target", "data", "--json", "--limit", "100"]
    result = CliRunner().invoke(cli, argv)
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _events(project: Path, name: str) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [event["payload"] for line in lines if (event := json.loads(line))["event"] == name]


def _text(project: Path, folder: str = _FOLDER) -> str:
    return (project / _DATA / folder / "TAG.md").read_text(encoding="utf-8")


def _values(project: Path, folder: str = _FOLDER) -> dict:
    return yaml.safe_load(_text(project, folder).split("---\n")[1])


def _bundle_lines(project: Path, folder: str = _FOLDER) -> list[str]:
    return [line for line in _text(project, folder).splitlines() if line.startswith("- 束〔")]


def _eml(path: Path, sender: str, subject: str, day: int, automatic: bool = True) -> None:
    head = f"From: 配信 <{sender}>\nTo: me@example.com\nDate: Mon, {day:02d} Nov 2026 10:00:00 +0900\n"
    head += "List-Unsubscribe: <mailto:stop@example.com>\n" if automatic else ""
    path.write_bytes(f"{head}Subject: {subject}\nContent-Type: text/plain; charset=utf-8\n\n本文\n".encode())


def _others(folder: Path, count: int) -> None:
    """束にならないファイル（名前に数字が無く、互いに違う）。"""
    for n in range(count):
        (folder / f"資料{chr(0x4E00 + n)}.pdf").write_bytes(b"%PDF-")


@pytest.fixture
def mails(tmp_path: Path, monkeypatch) -> Path:
    """上限を超えるフォルダ: 同じ送信元の自動送信メール 30 件、連番の名前 15 件、その他 10 件。"""
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = tmp_path / _DATA / _FOLDER
    folder.mkdir(parents=True)
    for n in range(30):
        _eml(folder / f"お知らせ{chr(0x4E00 + n)}.eml", _NEWS, f"週刊ニュース {chr(0x4E00 + n)}", 1 + n % 28)
    for n in range(1, 16):
        (folder / f"週報_{n:03d}.xlsx").write_bytes(b"x")
    _others(folder, 10)
    return tmp_path


def test_ac2_ac7_automatic_mail_from_one_sender_is_one_bundle_with_its_count_and_rule(mails, monkeypatch):
    code, _ = _patrol(mails, fake := _Fake(), monkeypatch)
    assert code == 0
    assert fake.count(stages.DOBERMAN_TAG_DATA) == 0  # 件数の多いフォルダはファイルを 1 件ずつ聞かない
    assert fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 2 and fake.count(stages.DOBERMAN_TAG_DATA_FOLDER) == 1
    auto, numbered = _bundle_lines(mails)
    assert auto.startswith(f"- 束〔自動送信のメール: {_NEWS}〕 | 30 件（送信日 20261101〜20261128）例: お知らせ一.eml")
    assert f"| {_NEWS} のまとまり | 名前だけ 30 | " in auto and re.search(r" \| [0-9a-f]{16}$", auto)
    assert numbered.startswith("- 束〔連番・日付違いの名前: 週報_#.xlsx〕 | 15 件（名前の日付なし）")
    text = _text(mails)
    assert "- .pdf: 10 件" in text and ".eml" not in text.split("- .pdf")[1]  # 束に入ったメールは拡張子の行に無い
    values = _values(mails)
    assert values | {"listing": "grouped", "files": 55, "unread": 55} == values and values["groups"]
    # 束の説明の資料は境界の中にあり、件名の例が載る
    [prompt] = [p for p in fake.prompts if "送信元: " in p]
    assert "件数: 30" in prompt and "- 週刊ニュース 一" in prompt


def test_ac3_mail_sent_by_people_is_not_an_automatic_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = tmp_path / _DATA / _FOLDER
    folder.mkdir(parents=True)
    for n in range(30):
        _eml(folder / f"見積{chr(0x4E00 + n)}.eml", "yamada@example.com", "見積の件", 2, automatic=False)
    _others(folder, 25)
    code, _ = _patrol(tmp_path, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 0
    assert _bundle_lines(tmp_path) == [] and "- .eml: 30 件" in _text(tmp_path)
    [read] = _events(tmp_path, "data_tag_headers_read")
    assert read | {"folder": _FOLDER, "files": 30, "automatic": 0, "failed": 0} == read


def _msg(path: Path, sender: str, subject: str, day: int, transport: bool = True) -> None:
    """Outlook のメール。``transport`` なら元のヘッダ（List-Unsubscribe 付き）を持つ（#3526）。"""
    head = f"From: 配信 <{sender}>\r\nDate: Mon, {day:02d} Nov 2026 10:00:00 +0900\r\n"
    head += "List-Unsubscribe: <mailto:stop@example.com>\r\n\r\n"
    strings = {0x0037: subject, 0x0C1A: "配信", 0x5D01: sender, 0x1000: "本文"} | ({0x007D: head} if transport else {})
    path.write_bytes(doberman_msg.message(strings, sent=datetime(2026, 11, day, 1, tzinfo=UTC)))


def test_ac7_outlook_mail_with_a_list_header_from_one_sender_is_one_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = tmp_path / _DATA / _FOLDER
    folder.mkdir(parents=True)
    for n in range(30):
        _msg(folder / f"お知らせ{chr(0x4E00 + n)}.msg", _NEWS, f"週刊ニュース {chr(0x4E00 + n)}", 1 + n % 28)
    _others(folder, 25)
    code, _ = _patrol(tmp_path, _Fake(), monkeypatch)
    assert code == 0
    [auto] = _bundle_lines(tmp_path)
    assert auto.startswith(f"- 束〔自動送信のメール: {_NEWS}〕 | 30 件（送信日 20261101〜20261128）例: お知らせ一.msg")
    assert ".msg" not in _text(tmp_path).split("- .pdf")[1]
    [read] = _events(tmp_path, "data_tag_headers_read")
    assert read | {"folder": _FOLDER, "files": 30, "automatic": 30, "failed": 0} == read


def test_ac8_outlook_mail_without_the_original_headers_is_not_an_automatic_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = tmp_path / _DATA / _FOLDER
    folder.mkdir(parents=True)
    for n in range(30):  # 社内で送られたメールなど。名前は連番にしない
        _msg(folder / f"見積{chr(0x4E00 + n)}.msg", "yamada@example.com", "見積の件", 2, transport=False)
    _others(folder, 25)
    code, _ = _patrol(tmp_path, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 0
    assert _bundle_lines(tmp_path) == [] and "- .msg: 30 件" in _text(tmp_path)
    [read] = _events(tmp_path, "data_tag_headers_read")
    assert read | {"folder": _FOLDER, "files": 30, "automatic": 0, "failed": 0} == read


def test_ac4_a_folder_under_the_limit_lists_each_mail_and_reads_no_headers(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = tmp_path / _DATA / _FOLDER
    folder.mkdir(parents=True)
    for n in range(30):
        _eml(folder / f"お知らせ{chr(0x4E00 + n)}.eml", _NEWS, "週刊ニュース", 3)
    code, _ = _patrol(tmp_path, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.count(stages.DOBERMAN_TAG_DATA) == 30 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 0
    assert _values(tmp_path)["listing"] == "lines" and "groups" not in _values(tmp_path)
    assert _bundle_lines(tmp_path) == [] and len(re.findall(r"^- お知らせ.+\.eml \| ", _text(tmp_path), re.M)) == 30
    assert _events(tmp_path, "data_tag_headers_read") == [] and _events(tmp_path, "data_tag_bundled") == []


def test_ac5_the_same_folder_gives_the_same_bundles_and_nothing_to_do(mails, monkeypatch):
    _patrol(mails, _Fake(), monkeypatch)
    before = _text(mails)
    code, payload = _patrol(mails, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.prompts == [] and payload["tag"]["outcome"] == "nothing_to_do"
    assert _text(mails) == before


def test_ac6_adding_one_mail_asks_only_for_its_bundle(mails, monkeypatch):
    _patrol(mails, _Fake(), monkeypatch)
    auto, numbered = _bundle_lines(mails)
    head = _values(mails)
    _eml(mails / _DATA / _FOLDER / "お知らせ追加.eml", _NEWS, "週刊ニュース 追加", 29)
    code, payload = _patrol(mails, fake := _Fake(), monkeypatch)
    assert code == 0 and len(fake.prompts) == 1 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 1
    assert payload["tag"]["processed"] == 1
    new_auto, new_numbered = _bundle_lines(mails)
    assert new_numbered == numbered and new_auto != auto and " | 31 件（送信日 20261101〜20261129）" in new_auto
    values = _values(mails)
    assert values["groups"] == head["groups"] and values["files"] == 56 and values["contents"] != head["contents"]
    assert {values["summary"], values["topic"]} == {head["summary"], head["topic"]}
    bundled = _events(mails, "data_tag_bundled")
    assert sorted((e["rule"], e["files"], e["outcome"]) for e in bundled) == [
        ("auto_mail", 31, "new"),
        ("numbered_names", 15, "kept"),
    ]
    [tagged] = _events(mails, "data_folder_tagged")
    assert tagged | {"bundles": 2, "bundles_asked": 1, "bundles_waiting": 0, "asked": []} == tagged


def test_ac8_bundles_are_logged_by_rule_folder_and_count_and_the_doctor_reads_them(mails, monkeypatch, capsys):
    _patrol(mails, _Fake(), monkeypatch)
    bundled = _events(mails, "data_tag_bundled")
    assert sorted((e["folder"], e["rule"], e["files"]) for e in bundled) == [
        (_FOLDER, "auto_mail", 30),
        (_FOLDER, "numbered_names", 15),
    ]
    logged = json.dumps(_events(mails, "data_tag_bundled") + _events(mails, "data_bundle_tag_started"))
    assert _NEWS not in logged and "週報_#" not in logged  # 送信元と名前の型は出さない（束は印で指す）
    for event in ("data_tag_bundled", "data_tag_headers_read", "data_bundle_tag_started", "data_bundle_tag_failed"):
        assert event in _VOCABULARY and event in (doctor.__doc__ or "")  # 診断の手引きに語彙が載る
    capsys.readouterr()
    run_doctor(str(mails), limit=5, json_output=True)
    runs = json.loads(capsys.readouterr().out)["runs"]
    events = [e for run in runs if run["run_kind"] == "patrol" for e in run.get("events", [])]
    seen = sorted((e["folder"], e["rule"], e["files"]) for e in events if e["event"] == "data_tag_bundled")
    assert seen == [("2_Data/メール/", "auto_mail", 30), ("2_Data/メール/", "numbered_names", 15)]


def test_ac11_ac12_numbered_names_bundle_and_json_without_numbers_stays_in_the_kinds(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = tmp_path / _DATA / "書き出し"
    folder.mkdir(parents=True)
    for n in range(1, 31):
        (folder / f"会議録_{n:03d}.pdf").write_bytes(b"%PDF-")
    for n in range(30):
        (folder / f"設定{chr(0x4E00 + n)}.json").write_text('{"a": 1, "b": 2}', encoding="utf-8")
    code, _ = _patrol(tmp_path, _Fake(), monkeypatch)
    assert code == 0
    [line] = _bundle_lines(tmp_path, "書き出し/")
    assert line.startswith("- 束〔連番・日付違いの名前: 会議録_#.pdf〕 | 30 件")
    assert "- .json: 30 件" in _text(tmp_path, "書き出し/")


def test_a_failed_bundle_call_leaves_the_folder_to_the_next_run(mails, monkeypatch):
    fake = _Fake()
    fake_reply = _reply

    def broken(prompt: str) -> dict:
        return {"summary": "改行\nを含む"} if "送信元: " in prompt else fake_reply(prompt)

    monkeypatch.setattr(f"{__name__}._reply", broken)
    code, _ = _patrol(mails, fake, monkeypatch)
    assert code == 1 and fake.count(stages.DOBERMAN_TAG_DATA_FOLDER) == 0  # 束が揃うまでフォルダには聞かない
    auto, _numbered = _bundle_lines(mails)
    assert not re.search(r"[0-9a-f]{16}$", auto)  # 説明を聞けなかった束は印を書かない
    assert _values(mails) | {"contents": "", "groups": ""} == _values(mails)
    [failed] = _events(mails, "data_bundle_tag_failed")
    assert failed | {"folder": _FOLDER, "reason": "invalid_output", "detail": "pattern"} == failed
    monkeypatch.setattr(f"{__name__}._reply", fake_reply)
    code, _ = _patrol(mails, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 1
    assert fake.count(stages.DOBERMAN_TAG_DATA_FOLDER) == 1


def test_an_old_grouped_tag_without_groups_is_rebuilt_once(mails, monkeypatch):
    _patrol(mails, _Fake(), monkeypatch)
    path = mails / _DATA / _FOLDER / "TAG.md"
    text = path.read_text(encoding="utf-8")
    old = re.sub(r"^groups: .+\n", "", text, flags=re.M)
    old = "\n".join(line for line in old.split("\n") if not line.startswith("- 束〔"))
    path.write_text(old.replace("summary: メールのフォルダ", "summary: 手で直した概要"), encoding="utf-8")
    code, _ = _patrol(mails, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 2
    assert len(_bundle_lines(mails)) == 2 and _values(mails)["summary"] == "手で直した概要"  # 利用者の直しは残す
    assert data_tag.read_tag(path.read_bytes()).values["groups"]


def test_3596_each_bundle_answer_leaves_one_turn_metrics(mails, monkeypatch):
    """#3596: 束とフォルダの応答 1 回ごとに ``turn_metrics`` が 1 件（stage ``patrol``）。"""
    code, _ = _patrol(mails, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.count(stages.DOBERMAN_TAG_DATA_BUNDLE) == 2
    assert len(_events(mails, "turn_metrics")) == len(fake.prompts) == 3
