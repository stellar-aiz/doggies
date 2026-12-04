"""注入物の置き場を Codex に読ませる（#2768）。``skills/extraRoots/set`` の呼び方・衝突・檻の絞り込み。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from doggies.services import confinement
from doggies.services.llm.backend import codex as codex_backend
from doggies.services.llm.backend.codex import _set_injected_skill_roots, _skills_deny_config
from doggies.services.llm.factory import supports_injected_skill_roots


class _FakeRunLog:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def event_sync(self, name: str, **payload: Any) -> None:
        self.events.append({"name": name, **payload})


class _FakeClient:
    """``skills/list`` と ``skills/extraRoots/set`` だけを持つ低レベル client。root は呼ぶたびに置き換わる。"""

    def __init__(self, builtin: tuple[str, ...], leaves_by_root: dict[str, tuple[str, ...]]) -> None:
        self.builtin = builtin
        self.leaves_by_root = leaves_by_root
        self.roots: list[str] = []
        self.calls: list[tuple[str, dict]] = []

    async def request(self, method: str, params: dict, *, response_model: Any = None) -> Any:
        self.calls.append((method, params))
        if method == "skills/extraRoots/set":
            self.roots = list(params["extraRoots"])
            return None
        names = list(self.builtin)
        for root in self.roots:
            names += [f"{Path(root).name}:{leaf}" for leaf in self.leaves_by_root[root]]
        return SimpleNamespace(data=[SimpleNamespace(skills=[SimpleNamespace(name=n) for n in names])])


def _plugin(place: Path, name: str, *leaves: str) -> Path:
    root = place / name
    for leaf in leaves:
        (root / "skills" / leaf).mkdir(parents=True)
        (root / "skills" / leaf / "SKILL.md").write_text("x", encoding="utf-8")
    return root


def _run(client: _FakeClient, roots: tuple[Path, ...]) -> tuple[tuple[str, ...], dict]:
    codex = SimpleNamespace(_client=client)
    return asyncio.run(_set_injected_skill_roots(codex, "/proj", roots, dog="husky", stage="chat"))


@pytest.fixture
def runlog(monkeypatch: pytest.MonkeyPatch) -> _FakeRunLog:
    from doggies.services import runlog as runlog_module

    fake = _FakeRunLog()
    monkeypatch.setattr(runlog_module, "current_runlog", lambda: fake)
    return fake


def test_every_root_is_set_in_one_call_and_names_are_plugin_leaf(tmp_path: Path) -> None:
    """[LOGIC] AC-2/AC-4: 全 root を 1 回の ``skills/extraRoots/set`` で渡し、``<plugin>:<leaf>`` が一覧に出る。"""
    a = _plugin(tmp_path, "acme", "probe", "report")
    b = _plugin(tmp_path, "beta", "probe")
    client = _FakeClient(("pdf:pdf",), {str(a): ("probe", "report"), str(b): ("probe",)})

    discovered, record = _run(client, (a, b))

    assert [m for m, _ in client.calls].count("skills/extraRoots/set") == 1
    assert client.roots == [str(a), str(b)]
    assert set(discovered) == {"pdf:pdf", "acme:probe", "acme:report", "beta:probe"}
    assert (record["set"], record["refused"]) == (["acme", "beta"], [])


def test_plugin_leaf_with_same_leaf_in_two_plugins_does_not_collide(tmp_path: Path) -> None:
    """[LOGIC] AC-7: 同じ leaf 名でも plugin 名が違えば別の名前なので、両方が届く。"""
    a = _plugin(tmp_path, "a", "foo")
    b = _plugin(tmp_path, "b", "foo")
    _, record = _run(_FakeClient((), {str(a): ("foo",), str(b): ("foo",)}), (a, b))
    assert (record["set"], record["refused"]) == (["a", "b"], [])


def test_plugin_clashing_with_a_name_codex_already_has_is_refused(tmp_path: Path, runlog) -> None:
    """[LOGIC] AC-7: Codex が元から持つ名前（``pdf:pdf``）と重なる plugin は渡さず、``name_conflict`` と名前を残す。"""
    clash = _plugin(tmp_path, "pdf", "pdf")
    fine = _plugin(tmp_path, "acme", "probe")
    client = _FakeClient(("pdf:pdf",), {str(clash): ("pdf",), str(fine): ("probe",)})

    discovered, record = _run(client, (clash, fine))

    assert client.roots == [str(fine)]
    assert record["refused"] == [{"name": "pdf:pdf", "reason": "name_conflict"}]
    assert record["set"] == ["acme"]
    assert discovered.count("pdf:pdf") == 1  # Codex 自前の 1 つだけ。plugin の分は並ばない


def test_nothing_is_set_when_every_plugin_is_refused(tmp_path: Path) -> None:
    clash = _plugin(tmp_path, "pdf", "pdf")
    client = _FakeClient(("pdf:pdf",), {str(clash): ("pdf",)})
    _, record = _run(client, (clash,))
    assert [m for m, _ in client.calls] == ["skills/list"]
    assert record["set"] == []


def test_deny_list_keeps_injected_plugin_names_but_not_the_refused_ones() -> None:
    """[LOGIC] AC-4: 許可名に入っている plugin の skill は無効化されない。渡さなかった名前は許可から外す。"""
    discovered = ("pdf:pdf", "acme:probe", "other:skill")
    config = _skills_deny_config(("acme:probe",), discovered)
    assert config is not None
    denied = {item["name"] for item in config["skills"]["config"]}
    assert denied == {"pdf:pdf", "other:skill"}


def test_roots_outside_the_tool_gate_read_roots_are_withheld_and_recorded(
    tmp_path: Path, runlog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[LOGIC] AC-6: 檻の読み取り範囲の外の置き場は Codex にも渡さず、名前を RunLog に残す（#2507 の不変則）。"""
    inside = _plugin(tmp_path / "declared", "acme", "probe")
    outside = _plugin(tmp_path / "undeclared", "beta", "probe")
    monkeypatch.setattr(confinement, "active_tool_gate_roots", lambda: ((tmp_path / "declared",), ()))
    client = _FakeClient((), {str(inside): ("probe",), str(outside): ("probe",)})

    _, record = _run(client, (inside, outside))

    assert client.roots == [str(inside)]
    assert (record["offered"], record["set"]) == (["acme", "beta"], ["acme"])
    (event,) = [e for e in runlog.events if e["name"] == "plugin_dirs_withheld"]
    assert (event["withheld"], event["reason"]) == (["beta"], "outside_tool_gate_read_roots")


def test_tool_gate_without_roots_withholds_everything(tmp_path: Path, runlog, monkeypatch: pytest.MonkeyPatch) -> None:
    """[LOGIC] AC-6: roots が届かない tool-layer の子には 1 つも渡さない（fail-closed）。"""
    root = _plugin(tmp_path, "acme", "probe")
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(confinement, "active_isolation_class", lambda: "tool-layer")
    monkeypatch.setattr(confinement, "active_tool_gate_roots", lambda: None)
    client = _FakeClient((), {str(root): ("probe",)})

    _, record = _run(client, (root,))

    assert client.roots == [] and record["set"] == []
    (event,) = [e for e in runlog.events if e["name"] == "plugin_dirs_withheld"]
    assert event["reason"] == "tool_gate_roots_unavailable"


def test_both_providers_declare_the_capability() -> None:
    """[LOGIC] AC-2/AC-5: Claude と Codex は能力 ``injected_skill_roots`` を持ち、未知の backend は持たない。"""
    assert supports_injected_skill_roots("claude") and supports_injected_skill_roots("codex")
    assert not supports_injected_skill_roots("other")
    assert hasattr(codex_backend, "_set_injected_skill_roots")
