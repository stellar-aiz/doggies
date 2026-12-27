"""固定分類にない要件の発見と外部提供を別々に検査する。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import improvement_discovery as discovery
from doggies.commands import improvement_review as review
from tests.commands.conversation_folder_fixtures import save_turn

DAY = datetime(2026, 12, 15, 12)
KEY = "sk1-" + "a" * 32
TEXT = "前回と同じ順に利用者が手作業で戻した"
ITEM = {
    "target": "時系列の比較",
    "observation": TEXT,
    "hypothesis": "順序を保持していない可能性",
    "expectation": "更新前の表示順を維持する",
    "proposal": "既存順を保存し再利用する",
    "turns": [1],
}


def _turn(root, prompt="並びを手で直しました", key=KEY, when=DAY, outcome="completed"):
    return save_turn(root, "husky", key, prompt=prompt, reply="値を更新しました", at=when, outcome=outcome)


def _invoke(project, discover=True):
    args = ["improvements", "--dir", str(project), "--from", "2026-12-15", "--to", "2026-12-15"]
    if discover:
        args.extend(["--discover", "--backend", "codex"])
    return CliRunner().invoke(cli, args)


def _review(root, folder):
    return CliRunner().invoke(
        cli, ["improvements-review", "--dir", str(root), "--run", folder.name, "--candidate", "1"]
    )


@pytest.fixture
def model(monkeypatch):
    class Backend:
        output = {"items": [dict(ITEM)]}
        prompts: list[str] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def turn(self, prompt):
            self.prompts.append(prompt)
            return SimpleNamespace(metrics=None, structured_output=self.output)

    backend = Backend()

    def resolve(spec, ctx, backend_name):
        assert not ctx.allowed_tools() and ctx.output_schema() == discovery.SCHEMA
        assert spec.name == "chat-discover" and backend_name == "codex"
        return backend

    monkeypatch.setattr(discovery, "resolve", resolve)
    monkeypatch.setattr(discovery.confinement, "reexec_confined", lambda *a, **kw: None)
    return backend


@pytest.fixture
def found(tmp_path, model):
    _turn(tmp_path)
    result = _invoke(tmp_path)
    assert result.exit_code == 0, (result.output, result.exception)
    (folder,) = (tmp_path / discovery.ROOT).iterdir()
    assert not list(folder.glob("share*"))
    return folder


def test_scope_completion_and_fork(tmp_path, model):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _turn(b, "別案件")
    _turn(a, "期間外", when=DAY - timedelta(days=1))
    _turn(a, "停止中", outcome="stopped")
    _turn(a)
    _turn(a, key="sk1-" + "b" * 32)
    _turn(a, "別の話", key="sk1-" + "c" * 32)
    assert _invoke(a, False).exit_code == 0
    assert not model.prompts
    result = _invoke(a)
    assert result.exit_code == 0, result.output
    assert len(model.prompts) == 2
    assert "別の話" not in model.prompts[0]
    assert "値を更新しました" in model.prompts[0]
    assert all(s not in str(model.prompts) for s in ("別案件", "期間外", "停止中", KEY))
    (file,) = (a / discovery.ROOT).glob("*/discovery.json")
    assert json.loads(file.read_bytes())["turns"] == 2


def test_no_interpretation_of_interruption_or_normal_completion(tmp_path, model):
    _turn(tmp_path, outcome="failed")
    assert _invoke(tmp_path).exit_code == 0
    assert not model.prompts
    _turn(tmp_path, "完了しました")
    model.output = {"items": []}
    result = _invoke(tmp_path)
    assert result.exit_code == 0 and "候補 0 件" in result.output
    assert not list((tmp_path / discovery.ROOT).glob("*/share*"))


@pytest.mark.parametrize(
    "invalid", [{"turns": [0]}, {"turns": [2]}, {"turns": [1, 1]}, {"other": "機密"}, {"target": " "}]
)
def test_reject_bad_model_response(tmp_path, model, invalid):
    _turn(tmp_path)
    model.output = {"items": [ITEM | invalid]}
    result = _invoke(tmp_path)
    assert result.exit_code and "機密" not in result.output
    assert not (tmp_path / discovery.ROOT).exists()


def test_failed_confinement_never_analyzes_on_host(tmp_path, model, monkeypatch):
    _turn(tmp_path)
    monkeypatch.setattr(discovery.confinement, "reexec_confined", lambda *a, **kw: 7)
    assert _invoke(tmp_path).exit_code == 7 and not model.prompts


@pytest.mark.parametrize(
    "leak",
    ["開発先の識別子ＡＢＣ", "/Users/taro", "秘密の案件", "資料は２億円", "並びを手で直しました", "非表示\u202e文字"],
)
def test_block_sensitive_and_quoted_content(tmp_path, found, monkeypatch, leak):
    path = found / "discovery.json"
    data = json.loads(path.read_bytes())
    data["candidates"][0]["item"]["proposal"] = leak
    path.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(review, "_confirm", lambda *_: pytest.fail("機械検査を通過した"))
    assert _review(tmp_path, found).exit_code
    assert not list(found.glob("share*"))


def test_human_confirmation_and_no_overwrite(tmp_path, found, monkeypatch):
    result = _review(tmp_path, found)
    assert result.exit_code and "対話端末" in result.output
    monkeypatch.setattr(review, "_confirm", lambda *_: False)
    assert _review(tmp_path, found).exit_code == 0
    assert not list(found.glob("share*"))
    monkeypatch.setattr(review, "_confirm", lambda *_: True)
    result = _review(tmp_path, found)
    assert result.exit_code == 0, result.output
    out = found / "share-1.md"
    text = out.read_text(encoding="utf8")
    assert TEXT in text and KEY not in text and "値を更新" not in text
    out.write_text("確認済み", encoding="utf8")
    assert _review(tmp_path, found).exit_code and out.read_text(encoding="utf8") == "確認済み"


def test_recheck_after_confirmation(tmp_path, found, monkeypatch):
    def changed(*args):
        _turn(tmp_path, "変更", when=DAY + timedelta(minutes=2))
        return True

    monkeypatch.setattr(review, "_confirm", changed)
    assert _review(tmp_path, found).exit_code and not list(found.glob("share*"))


def test_split_and_oversize_fail_closed(tmp_path, model):
    for i in range(2):
        _turn(tmp_path, "長" * 13000, when=DAY + timedelta(minutes=i))
    assert _invoke(tmp_path).exit_code == 0
    assert len(model.prompts) == 2
    _turn(tmp_path, "長" * 24001, when=DAY + timedelta(minutes=3))
    result = _invoke(tmp_path)
    assert result.exit_code and "turn_too_long" in result.output
    assert len(list((tmp_path / discovery.ROOT).glob("*/discovery.json"))) == 1
