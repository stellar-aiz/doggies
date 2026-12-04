"""``services/plugin_store`` の unit test（#2311）。

schema（``core/schema/plugin.schema.json``）・discover / manifest の判定・``.git`` のファイル読み・
``build.plugins`` を固定する。git の実 repo が要るものは ``tests/commands/test_plugin_cli.py`` 側。
"""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest

from doggies import assets
from doggies.services import plugin_store
from tests.link_fixtures import make_dir_link, make_symlink
from tests.plugin_fixtures import MANIFEST_PATH, write_manifest, write_plugin_v2, write_skill

#: 実 plugin（stellar-aiz/doggies-duediligence-plugin の v2）の中身を、plugin_api 3（#3274）の宣言にしたもの。
REAL_MANIFEST: dict = {
    "name": "duediligence",
    "version": "0.2.0",
    "requires": {"doggies": ">=0.15", "plugin_api": 3},
    "families": [
        {
            "name": "dd",
            "title": "企業調査",
            "skills": "skills",
            "cards": [
                {
                    "skill": "prep",
                    "title": "企業のデューデリジェンス",
                    "hint": "会社名と目的を伝えると前提の確認から始めます",
                }
            ],
        }
    ],
}

#: 実 plugin（stellar-aiz/doggies-softwaredev-plugin main @ 311419f）の中身を plugin_api 3 の宣言にしたもの。host で
#: 動かす道具を ``tools`` に宣言する（#2310 v2-6 D16、#2440）。
SOFTWAREDEV_MANIFEST: dict = {
    "name": "softwaredev",
    "version": "0.1.0",
    "requires": {"doggies": ">=0.16", "plugin_api": 3},
    "families": [
        {
            "name": "dev",
            "skills": "skills",
            "cards": [
                {
                    "skill": "codebase-map",
                    "title": "コードを読んで全体像を書く",
                    "hint": "地図を project に残したいとき",
                },
                {"skill": "issue", "title": "Issue を起こす", "hint": "受け入れ条件つきの Issue を出したいとき"},
                {
                    "skill": "implement",
                    "title": "Issue を実装して PR を出す",
                    "hint": "作業ツリーで実装し PR を出したいとき",
                },
            ],
        }
    ],
    "tools": {
        "repo-add": {"run": "tools/repo_add.py"},
        "pr-create": {"run": "tools/pr_create.py"},
        "issue-create": {"run": "tools/issue_create.py"},
    },
}

#: v1（plugin = 追加の犬。#2310 §3）の宣言。本体は版の不一致として拒否する。
V1_MANIFEST: dict = {
    "name": "duediligence",
    "version": "0.1.0",
    "requires": {"doggies": ">=0.15", "plugin_api": 1, "wire": 1},
    "python": {"package": "doggies_plugin_duediligence", "host": {}},
    "dogs": {"analyst": {"stages": "dogs/analyst", "skills": "skills/analyst", "backends": ["claude"]}},
}

#: plugin_api 2（repo root の plugin.json の形）の宣言。family が無く、おすすめ操作を直接書く。
V2_ROOT_MANIFEST: dict = {
    "name": "duediligence",
    "version": "0.2.0",
    "requires": {"doggies": ">=0.15", "plugin_api": 2},
    "suggestions": {"husky": [{"title": "t", "hint": "h", "prompt": "/duediligence:prep"}]},
    "skills": "skills",
}

#: 人が desktop から道具を動かす入口（#2716）。``run`` と ``grant.tools`` は ``tools`` の名前、``grant.prefix`` は
#: ``input.name``。desktop はこれを宣言どおりに組み、plugin 名・道具名の意味を知らない。
ACTIONS: dict = {
    "project_settings": [
        {
            "title": "開発 repo",
            "hint": "GitHub の repo を取り込み、犬が使う道具をまとめて許可する",
            "run": "repo-add",
            "input": {"name": "repo", "label": "GitHub の repo", "placeholder": "github.com/org/repo"},
            "grant": {"tools": ["repo-add", "pr-create"], "prefix": "repo"},
        }
    ]
}


def _with_actions(actions: dict | None = None) -> dict:
    data = copy.deepcopy(SOFTWAREDEV_MANIFEST)
    data["actions"] = copy.deepcopy(ACTIONS if actions is None else actions)
    return data


def _keys(errors: list[dict[str, str]]) -> list[str]:
    return [e["key"] for e in errors]


def _write_plugin(root: Path, name: str, manifest: dict | str | None, *, leaves: tuple[str, ...] = ("prep",)) -> Path:
    """``root/<name>/`` に宣言（文字列ならそのまま）と ``skills/<leaf>/SKILL.md`` を書く。"""
    path = root / name
    path.mkdir(parents=True)
    if isinstance(manifest, str):
        (path / MANIFEST_PATH).parent.mkdir()
        (path / MANIFEST_PATH).write_text(manifest, encoding="utf-8")
    elif manifest is not None:
        write_manifest(path, manifest)
    for leaf in leaves:
        write_skill(path / "skills", leaf)
    return path


class TestSchema:
    def test_real_plugin_manifest_is_valid(self) -> None:
        """[LOGIC] 実 plugin の中身を plugin_api 3 で書いた宣言は schema を通る。"""
        assert plugin_store.validate_manifest(copy.deepcopy(REAL_MANIFEST)) == []

    def test_minimal_manifest_is_valid(self) -> None:
        """``families`` と ``tools`` は省ける（skill を持たない plugin）。"""
        data = {"name": "dd", "version": "1", "requires": {"doggies": ">=0.15", "plugin_api": 3}}
        assert plugin_store.validate_manifest(data) == []

    def test_tools_manifest_is_valid(self) -> None:
        """[LOGIC] AC-1 / AC-5: ``tools`` を持つ実 plugin（softwaredev）は schema を通る。"""
        assert plugin_store.validate_manifest(copy.deepcopy(SOFTWAREDEV_MANIFEST)) == []
        assert SOFTWAREDEV_MANIFEST["requires"]["plugin_api"] == plugin_store.MANIFEST_API_VERSION == 3

    def test_actions_manifest_is_valid(self) -> None:
        """[LOGIC] #2716 AC-1: ``actions.project_settings`` を 1 つ宣言した宣言は schema と参照整合を通る。"""
        assert plugin_store.validate_manifest(_with_actions()) == []
        action = {"title": "t", "run": "repo-add", "input": {"name": "x", "label": "X"}}
        assert plugin_store.validate_manifest(_with_actions({"project_settings": [action]})) == []

    @pytest.mark.parametrize(
        ("mutate", "expected_key"),
        [
            (lambda a: a.__setitem__("run", "nope"), "actions.project_settings.0.run"),
            (lambda a: a["grant"]["tools"].append("nope"), "actions.project_settings.0.grant.tools.2"),
            (lambda a: a["grant"].__setitem__("prefix", "other"), "actions.project_settings.0.grant.prefix"),
        ],
    )
    def test_action_references_must_resolve(self, mutate, expected_key: str) -> None:
        """[LOGIC] #2716 AC-2: ``run`` / ``grant.tools`` は ``tools`` の名前、``grant.prefix`` は ``input.name``。"""
        data = _with_actions()
        mutate(data["actions"]["project_settings"][0])
        assert _keys(plugin_store.validate_manifest(data)) == [expected_key]

    @pytest.mark.parametrize(
        ("path", "expected_key"),
        [
            (("actions", "other_surface"), "actions.other_surface"),
            (("actions", "project_settings", 0, "colour"), "actions.project_settings.0.colour"),
            (("actions", "project_settings", 0, "input", "kind"), "actions.project_settings.0.input.kind"),
            (("actions", "project_settings", 0, "grant", "auto"), "actions.project_settings.0.grant.auto"),
        ],
    )
    def test_action_unknown_keys_and_surfaces_are_rejected(self, path: tuple, expected_key: str) -> None:
        """[LOGIC] #2716: 面は project_settings だけ。action / input / grant の未知のキーは拒む。"""
        data = _with_actions()
        node: object = data
        for part in path[:-1]:
            node = node[part]  # type: ignore[index]
        node[path[-1]] = "x"  # type: ignore[index]
        assert _keys(plugin_store.validate_manifest(data)) == [expected_key]

    @pytest.mark.parametrize("missing", ["title", "run", "input"])
    def test_action_fields_are_required(self, missing: str) -> None:
        data = _with_actions()
        del data["actions"]["project_settings"][0][missing]
        assert _keys(plugin_store.validate_manifest(data)) == [f"actions.project_settings.0.{missing}"]

    def test_action_grant_needs_at_least_one_tool(self) -> None:
        data = _with_actions()
        data["actions"]["project_settings"][0]["grant"]["tools"] = []
        assert _keys(plugin_store.validate_manifest(data)) == ["actions.project_settings.0.grant.tools"]

    @pytest.mark.parametrize("run", ["../x.py", "/abs/x.py", "C:\\x.py", "tools/x.sh", "tools/x", ""])
    def test_tool_run_must_be_a_py_inside_the_checkout(self, run: str) -> None:
        """[LOGIC] AC-2: ``run`` は checkout 相対で ``.py`` で終わる。不備は ``tools.<name>.run`` で出る。"""
        data = copy.deepcopy(SOFTWAREDEV_MANIFEST)
        data["tools"]["pr-create"]["run"] = run
        assert set(_keys(plugin_store.validate_manifest(data))) == {"tools.pr-create.run"}

    def test_tool_run_is_required(self) -> None:
        data = copy.deepcopy(SOFTWAREDEV_MANIFEST)
        data["tools"]["pr-create"] = {}
        assert _keys(plugin_store.validate_manifest(data)) == ["tools.pr-create.run"]

    def test_tool_must_be_an_object(self) -> None:
        data = copy.deepcopy(SOFTWAREDEV_MANIFEST)
        data["tools"]["pr-create"] = "tools/pr_create.py"
        assert _keys(plugin_store.validate_manifest(data)) == ["tools.pr-create"]

    @pytest.mark.parametrize(
        ("name", "expected_key"), [("", "tools."), ("a b", "tools.a b"), ("..", "tools..."), ("-x", "tools.-x")]
    )
    def test_tool_names_follow_the_skill_leaf_rule(self, name: str, expected_key: str) -> None:
        """[LOGIC] AC-4: 不正な名前は dotted path で出る。不正な名前が 1 つあっても正しい名前は errors に出ない。"""
        data = copy.deepcopy(SOFTWAREDEV_MANIFEST)
        data["tools"][name] = {"run": "tools/x.py"}
        assert _keys(plugin_store.validate_manifest(data)) == [expected_key]

    def test_tool_names_share_the_skill_leaf_rule(self) -> None:
        """道具の名前の字種は skill の葉（``assets.SKILL_LEAF_RE``）と同じ。schema の写しが drift しない。"""
        schema = json.loads(plugin_store.schema_path().read_text(encoding="utf-8"))
        assert schema["properties"]["tools"]["propertyNames"]["pattern"] == f"^{assets.SKILL_LEAF_RE.pattern}$"

    @pytest.mark.parametrize(
        ("path", "expected_key"),
        [
            ((), "surprise"),
            (("requires",), "requires.surprise"),
            (("families", 0), "families.0.surprise"),
            (("families", 0, "cards", 0), "families.0.cards.0.surprise"),
            (("tools", "pr-create"), "tools.pr-create.surprise"),
        ],
    )
    def test_unknown_key_is_rejected_at_every_fixed_object(self, path: tuple, expected_key: str) -> None:
        """[LOGIC] AC-4: 未知のキーはどの固定 object でも拒否され、キーの名前まで出る。"""
        data = copy.deepcopy(SOFTWAREDEV_MANIFEST)
        target = data
        for part in path:
            target = target[part]
        target["surprise"] = 1
        found = plugin_store.manifest_findings(data)
        assert expected_key in _keys([e for _, e in found])
        assert {code for code, _ in found} == {"manifest_invalid"}

    @pytest.mark.parametrize("key", ["suggestions", "skills"])
    def test_plugin_api_2_keys_are_unknown(self, key: str) -> None:
        """[LOGIC] #3274: plugin_api 2 の ``suggestions``・``skills`` は 3 では未知のキー（family に宣言する）。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data[key] = copy.deepcopy(V2_ROOT_MANIFEST[key])
        assert _keys(plugin_store.validate_manifest(data)) == [key]

    @pytest.mark.parametrize("missing", ["name", "skills"])
    def test_family_fields_are_required(self, missing: str) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        del data["families"][0][missing]
        assert _keys(plugin_store.validate_manifest(data)) == [f"families.0.{missing}"]

    def test_families_cannot_be_empty(self) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"] = []
        assert _keys(plugin_store.validate_manifest(data)) == ["families"]

    def test_family_names_are_unique(self) -> None:
        """[LOGIC] #3274: family の名前は plugin の中で一意（desktop の開閉の記憶の鍵）。2 つ目の位置で出る。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"].append({"name": "dd", "skills": "other"})
        assert _keys(plugin_store.validate_manifest(data)) == ["families.1.name"]

    def test_card_needs_only_the_skill(self) -> None:
        """[LOGIC] #3274: カードの題・説明は省ける（既定は葉の名前と ``SKILL.md`` の description）。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["cards"] = [{"skill": "prep"}]
        assert plugin_store.validate_manifest(data) == []
        data["families"][0]["cards"] = [{"title": "t"}]
        assert _keys(plugin_store.validate_manifest(data)) == ["families.0.cards.0.skill"]

    @pytest.mark.parametrize("key", ["prompt", "family"])
    def test_card_cannot_carry_the_prompt(self, key: str) -> None:
        """[LOGIC] #3274: 起動の発話は本体が組み立てる。宣言には書かせない。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["cards"][0][key] = "/duediligence:prep"
        assert _keys(plugin_store.validate_manifest(data)) == [f"families.0.cards.0.{key}"]

    def test_launcher_copy_is_optional_and_roundtrips(self, tmp_path: Path) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["requires"]["doggies"] = ">=0.20.0"
        launcher = {"question": "何を調べますか？", "placeholder": "例: 対象会社"}
        data["families"][0]["cards"][0]["launcher"] = launcher
        assert plugin_store.validate_manifest(data) == []
        entry = plugin_store.inspect_entry(_write_plugin(tmp_path, "duediligence", data))
        assert entry.to_dict()["suggestions"]["husky"][0]["cards"][0]["launcher"] == launcher

    def test_files_launcher_roundtrips_and_rejects_unsafe_paths(self, tmp_path: Path) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["requires"]["doggies"] = ">=0.20.0"
        files = {"folder": "3_Work", "filename": "INSTRUCTION.md", "scope": "children", "selectionRequired": True}
        data["families"][0]["cards"][0]["launcher"] = {"type": "files", "files": files}
        assert plugin_store.validate_manifest(data) == []
        entry = plugin_store.inspect_entry(_write_plugin(tmp_path, "duediligence", data))
        assert entry.to_dict()["suggestions"]["husky"][0]["cards"][0]["launcher"] == {"type": "files", "files": files}
        for bad in ("/tmp", "../secret", "3_Work/.doggies", "3_Work/../secret"):
            files["folder"] = bad
            assert plugin_store.validate_manifest(data)
        files["folder"] = "3_Work"
        for bad in ("notes.txt", "../note.md", ".hidden.md"):
            files["filename"] = bad
            assert plugin_store.validate_manifest(data)
        files["filename"] = "INSTRUCTION.md"
        files["scope"] = "recursive"
        assert plugin_store.validate_manifest(data)

    @pytest.mark.parametrize(
        "launcher,field",
        [
            ({}, "launcher"),
            ({"question": ""}, "question"),
            ({"placeholder": "  "}, "placeholder"),
            ({"other": "x"}, "other"),
        ],
    )
    def test_bad_launcher_copy_names_its_field(self, launcher: dict, field: str) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["cards"][0]["launcher"] = launcher
        assert field in _keys(plugin_store.validate_manifest(data))[0]

    def test_v1_manifest_is_rejected_as_a_version_mismatch(self) -> None:
        """[LOGIC] AC: v1 の宣言は版の不一致（``api_mismatch``）。未知のキー（python / dogs）を並べない。"""
        found = plugin_store.manifest_findings(copy.deepcopy(V1_MANIFEST))
        assert [(code, error["key"]) for code, error in found] == [("api_mismatch", "requires.plugin_api")]
        assert "plugin_api 1" in found[0][1]["message"] and "plugin_api 3" in found[0][1]["message"]

    def test_plugin_api_2_is_a_version_mismatch_with_a_hint(self) -> None:
        """[LOGIC] #3274: plugin_api 2 の形を新しい置き場に置いても版の不一致で止まり、families を案内する。"""
        found = plugin_store.manifest_findings(copy.deepcopy(V2_ROOT_MANIFEST))
        assert [(code, error["key"]) for code, error in found] == [("api_mismatch", "requires.plugin_api")]
        assert "families" in found[0][1]["message"]

    @pytest.mark.parametrize("api", [4, 0])
    def test_other_integer_versions_are_mismatches(self, api: int) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["requires"]["plugin_api"] = api
        assert [code for code, _ in plugin_store.manifest_findings(data)] == ["api_mismatch"]

    @pytest.mark.parametrize("api", ["3", True, None])
    def test_non_integer_version_is_a_schema_error(self, api: object) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["requires"]["plugin_api"] = api
        assert plugin_store.manifest_findings(data)[0][0] == "manifest_invalid"

    def test_missing_required_key_names_the_key(self) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        del data["requires"]["plugin_api"]
        assert _keys(plugin_store.validate_manifest(data)) == ["requires.plugin_api"]

    @pytest.mark.parametrize("name", ["../evil", "Due", "a/b", "", "-due", "1due", "due diligence"])
    def test_name_must_be_a_single_safe_component(self, name: str) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["name"] = name
        assert "name" in _keys(plugin_store.validate_manifest(data))

    @pytest.mark.parametrize("name", ["due-diligence", "stellar-skills", "dd_v2"])
    def test_name_may_contain_hyphens(self, name: str) -> None:
        """[LOGIC] #3274: Claude Code の plugin 名と同じく ``-`` を許す。schema と ``PLUGIN_NAME_RE`` は同じ規則。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["name"] = name
        assert plugin_store.validate_manifest(data) == []
        assert plugin_store.PLUGIN_NAME_RE.fullmatch(name)
        schema = json.loads(plugin_store.schema_path().read_text(encoding="utf-8"))
        assert schema["properties"]["name"]["pattern"] == plugin_store.PLUGIN_NAME_RE.pattern

    def test_connector_names_keep_the_old_rule(self) -> None:
        """connector の名前（``NAME_RE``）は変えない（#3274 が許したのは plugin の名前だけ）。"""
        assert not plugin_store.NAME_RE.fullmatch("due-diligence")

    @pytest.mark.parametrize("value", ["/abs/skills", "../outside", "skills/../../x", "C:/skills"])
    def test_paths_must_stay_inside_the_checkout(self, value: str) -> None:
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["skills"] = value
        assert _keys(plugin_store.validate_manifest(data)) == ["families.0.skills"]


#: ``REAL_MANIFEST`` の ``plugin list --json`` の ``suggestions``（desktop との契約。#3274 で family ごとにした）。
REAL_SUGGESTIONS: dict = {
    "husky": [
        {
            "name": "dd",
            "title": "企業調査",
            "cards": [
                {
                    "title": "企業のデューデリジェンス",
                    "hint": "会社名と目的を伝えると前提の確認から始めます",
                    "prompt": "/duediligence:prep",
                }
            ],
        }
    ]
}


def _cards(entry: plugin_store.PluginEntry) -> list[tuple[str, str, str, str]]:
    """``(family, title, hint, prompt)`` の平らな列（並び順の検査用）。"""
    return [
        (family["name"], card["title"], card["hint"], card["prompt"])
        for family in entry.suggestions()["husky"]
        for card in family["cards"]
    ]


class TestDiscover:
    def test_empty_root_is_not_installed(self, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 置き場が無い / 空 = 未導入（空配列）。"""
        assert plugin_store.discover(tmp_path / "absent") == []
        assert plugin_store.discover(tmp_path) == []

    def test_valid_entry_is_installed(self, tmp_path: Path) -> None:
        _write_plugin(tmp_path, "duediligence", REAL_MANIFEST)
        (entry,) = plugin_store.discover(tmp_path)
        assert entry.status == "installed"
        assert entry.detail_code is None
        assert "dogs" not in entry.to_dict() and "package" not in entry.to_dict()
        assert entry.suggestions() == REAL_SUGGESTIONS

    def test_family_without_cards_lists_every_leaf_with_its_description(self, tmp_path: Path) -> None:
        """[LOGIC] #3274 AC-7: ``cards`` を書かない family は、葉をすべて名前順に、葉の名前と ``SKILL.md`` の
        description（YAML の折り返しも 1 行に畳む）のカードにする。family の題の既定は名前。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"] = [{"name": "analysis", "skills": "skills/analysis"}]
        path = _write_plugin(tmp_path, "duediligence", data, leaves=())
        write_skill(path / "skills" / "analysis", "get-market-share", "市場シェアを調べる")
        folded = path / "skills" / "analysis" / "bench"
        folded.mkdir()
        (folded / "SKILL.md").write_text(
            "---\nname: bench\ndescription: >\n  競合と\n  比べる\n---\n", encoding="utf-8"
        )
        hidden = path / "skills" / "analysis" / ".hidden"
        hidden.mkdir()
        (hidden / "SKILL.md").write_text("---\nname: hidden\n---\n", encoding="utf-8")  # 配送が拒む名前はカードにしない
        bare = path / "skills" / "analysis" / "zz-bare"
        bare.mkdir()
        (bare / "SKILL.md").write_text("本文だけ\n", encoding="utf-8")
        entry = plugin_store.inspect_entry(path)
        assert entry.status == "installed", entry.errors
        assert entry.suggestions() == {
            "husky": [
                {
                    "name": "analysis",
                    "title": "analysis",
                    "cards": [
                        {"title": "bench", "hint": "競合と 比べる", "prompt": "/duediligence:bench"},
                        {
                            "title": "get-market-share",
                            "hint": "市場シェアを調べる",
                            "prompt": "/duediligence:get-market-share",
                        },
                        {"title": "zz-bare", "hint": "", "prompt": "/duediligence:zz-bare"},
                    ],
                }
            ]
        }

    def test_family_with_cards_lists_only_the_declared_skills(self, tmp_path: Path) -> None:
        """[LOGIC] #3274 AC-8: ``cards`` を書いた family は、書いた skill だけを書いた順に、書いた題・説明で並べる。
        題・説明を省いたカードは葉の名前と description。2 つの family は宣言の順に並ぶ。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"] = [
            {
                "name": "dd",
                "title": "企業調査",
                "skills": "skills/dd",
                "cards": [{"skill": "zeta", "title": "Z"}, {"skill": "alpha"}],
            },
            {"name": "ops", "skills": "skills/ops"},
        ]
        path = _write_plugin(tmp_path, "duediligence", data, leaves=())
        for leaf in ("alpha", "beta", "zeta"):
            write_skill(path / "skills" / "dd", leaf)
        write_skill(path / "skills" / "ops", "run")
        entry = plugin_store.inspect_entry(path)
        assert entry.status == "installed", entry.errors
        assert _cards(entry) == [
            ("dd", "Z", "zeta の skill", "/duediligence:zeta"),
            ("dd", "alpha", "alpha の skill", "/duediligence:alpha"),
            ("ops", "run", "run の skill", "/duediligence:run"),
        ]

    def test_linked_leaves_get_no_card(self, tmp_path: Path) -> None:
        """[LOGIC] #3274: 配送が写さない葉（リンクを含む物）はカードにしない。``cards`` に書いた skill でも同じで、
        family の dir がリンクならその family は出さない（届かない skill のカードを出さない）。"""
        outside = tmp_path / "outside"
        write_skill(outside, "leak")
        write_skill(outside / "skills", "elsewhere")
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"] = [
            {"name": "dd", "skills": "skills/dd"},
            {"name": "picked", "skills": "skills/picked", "cards": [{"skill": "leak"}, {"skill": "ok"}]},
            {"name": "linked", "skills": "skills/linked"},
        ]
        path = _write_plugin(tmp_path / "plugins", "duediligence", data, leaves=())
        write_skill(path / "skills" / "dd", "prep")
        make_dir_link(path / "skills" / "dd" / "leak2", outside / "leak")
        write_skill(path / "skills" / "picked", "ok")
        make_dir_link(path / "skills" / "picked" / "leak", outside / "leak")
        make_dir_link(path / "skills" / "linked", outside / "skills")
        entry = plugin_store.inspect_entry(path)
        assert entry.status == "installed", entry.errors
        assert [(family, prompt) for family, _t, _h, prompt in _cards(entry)] == [
            ("dd", "/duediligence:prep"),
            ("picked", "/duediligence:ok"),
        ]

    def test_same_leaf_in_two_families_is_rejected(self, tmp_path: Path) -> None:
        """[LOGIC] #3274 AC-5: family をまたいで同じ名前の葉があれば manifest_invalid で、理由に名前が出る。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"] = [{"name": "a", "skills": "skills/a"}, {"name": "b", "skills": "skills/b"}]
        path = _write_plugin(tmp_path, "duediligence", data, leaves=())
        write_skill(path / "skills" / "a", "grill")
        write_skill(path / "skills" / "b", "grill")
        entry = plugin_store.inspect_entry(path)
        assert (entry.status, entry.detail_code) == ("invalid", "manifest_invalid")
        assert _keys(entry.errors) == ["families.1.skills"]
        assert "grill" in entry.errors[0]["message"] and "a" in entry.errors[0]["message"]
        assert entry.suggestions() == {}

    def test_card_for_a_missing_skill_is_rejected(self, tmp_path: Path) -> None:
        """[LOGIC] #3274: ``cards`` の ``skill`` はその family の葉でなければならない。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["cards"][0]["skill"] = "absent"
        entry = plugin_store.inspect_entry(_write_plugin(tmp_path, "duediligence", data))
        assert (entry.detail_code, _keys(entry.errors)) == ("manifest_invalid", ["families.0.cards.0.skill"])

    def test_family_without_leaves_lists_no_suggestions(self, tmp_path: Path) -> None:
        """葉の無い family は installed のまま、おすすめ操作を出さない（犬の key も出さない）。"""
        data = copy.deepcopy(REAL_MANIFEST)
        del data["families"][0]["cards"]
        entry = plugin_store.inspect_entry(_write_plugin(tmp_path, "duediligence", data, leaves=()))
        assert (entry.status, entry.suggestions()) == ("installed", {})

    def test_tools_entry_is_installed_when_every_run_exists(self, tmp_path: Path) -> None:
        """[LOGIC] AC-6: ``tools`` を持つ plugin は installed で、``to_dict()`` に ``tools: {name: {run}}`` が出る。"""
        path = write_plugin_v2(tmp_path, "softwaredev", tools=("repo-add", "pr-create"))
        entry = plugin_store.inspect_entry(path)
        assert (entry.status, entry.detail_code) == ("installed", None)
        assert entry.to_dict()["tools"] == {
            "pr-create": {"run": "tools/pr_create.py"},
            "repo-add": {"run": "tools/repo_add.py"},
        }
        plain = plugin_store.inspect_entry(_write_plugin(tmp_path, "duediligence", REAL_MANIFEST))
        assert plain.to_dict()["tools"] == {}

    def test_actions_entry_lists_the_declaration_as_is(self, tmp_path: Path) -> None:
        """[LOGIC] #2716 AC-1: ``actions`` を宣言した plugin は installed で、``to_dict()`` に宣言がそのまま出る。
        宣言の無い plugin には空の ``{}``。"""
        path = write_plugin_v2(tmp_path, "softwaredev", tools=("repo-add", "pr-create"), actions=ACTIONS)
        entry = plugin_store.inspect_entry(path)
        assert (entry.status, entry.detail_code) == ("installed", None)
        assert entry.to_dict()["actions"] == ACTIONS
        plain = plugin_store.inspect_entry(_write_plugin(tmp_path, "duediligence", REAL_MANIFEST))
        assert plain.to_dict()["actions"] == {}

    def test_actions_referencing_an_undeclared_tool_is_manifest_invalid(self, tmp_path: Path) -> None:
        """[LOGIC] #2716 AC-2: 置き場の entry でも参照の不備は manifest_invalid と dotted key で出る。"""
        path = write_plugin_v2(tmp_path, "softwaredev", tools=("pr-create",), actions=ACTIONS)
        entry = plugin_store.inspect_entry(path)
        assert (entry.status, entry.detail_code) == ("invalid", "manifest_invalid")
        assert _keys(entry.errors) == ["actions.project_settings.0.run", "actions.project_settings.0.grant.tools.0"]
        assert entry.to_dict()["actions"] == {}

    def test_tool_run_symlink_is_followed(self, tmp_path: Path) -> None:
        """``run`` が symlink なら参照先で判定する（host で直接動かし、檻へは写さない。#2440 意思決定の細部）。"""
        path = write_plugin_v2(tmp_path, "softwaredev", tools=("repo-add",))
        real = tmp_path / "outside.py"
        real.write_text("", encoding="utf-8")
        script = path / "tools" / "repo_add.py"
        script.unlink()
        make_symlink(script, real)
        assert plugin_store.inspect_entry(path).status == "installed"

    @pytest.mark.parametrize("shape", ["missing", "directory", "dangling_symlink"])
    def test_missing_tool_run_is_manifest_invalid(self, tmp_path: Path, shape: str) -> None:
        """[LOGIC] AC-3: ``run`` が無い（dir・切れた symlink も）と ``manifest_invalid`` で ``tools.<name>.run``。"""
        path = write_plugin_v2(tmp_path, "softwaredev", tools=("repo-add", "pr-create"))
        script = path / "tools" / "pr_create.py"
        script.unlink()
        if shape == "directory":
            script.mkdir()
        elif shape == "dangling_symlink":
            make_symlink(script, tmp_path / "gone.py")
        manifest, code, errors = plugin_store.read_manifest(path)
        assert manifest is not None and code == "manifest_invalid"
        assert _keys(errors) == ["tools.pr-create.run"]
        entry = plugin_store.inspect_entry(path)
        assert (entry.status, entry.phase, entry.detail_code) == ("invalid", "manifest", "manifest_invalid")
        assert entry.to_dict()["tools"] == {}

    def test_invalid_manifest_reports_key(self, tmp_path: Path) -> None:
        """[LOGIC] AC-2 / AC-3: 不備あり = invalid + manifest_invalid + キー名。おすすめ操作は出さない。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["cards"][0]["surprise"] = True
        _write_plugin(tmp_path, "duediligence", data)
        (entry,) = plugin_store.discover(tmp_path)
        assert (entry.status, entry.phase, entry.detail_code) == ("invalid", "manifest", "manifest_invalid")
        assert _keys(entry.errors) == ["families.0.cards.0.surprise"]
        assert entry.suggestions() == {}
        assert entry.to_dict()["suggestions"] == {}

    def test_v1_entry_is_invalid_at_manifest_with_api_mismatch(self, tmp_path: Path) -> None:
        """[LOGIC] AC: v1 の plugin は invalid（理由は版の不一致）。"""
        _write_plugin(tmp_path, "duediligence", V1_MANIFEST)
        (entry,) = plugin_store.discover(tmp_path)
        assert (entry.status, entry.phase, entry.detail_code) == ("invalid", "manifest", "api_mismatch")
        assert _keys(entry.errors) == ["requires.plugin_api"]
        record = plugin_store.entry_lifecycle(entry)[-1]["payload"]
        assert (record["phase"], record["outcome"], record["detail_code"]) == ("manifest", "failed", "api_mismatch")

    def test_broken_json_and_missing_manifest(self, tmp_path: Path) -> None:
        _write_plugin(tmp_path, "broken", "{not json")
        _write_plugin(tmp_path, "empty", None)
        broken, empty = plugin_store.discover(tmp_path)
        assert (broken.detail_code, _keys(broken.errors)) == ("manifest_invalid", ["$"])
        assert empty.detail_code == "manifest_missing"
        assert MANIFEST_PATH in empty.errors[0]["message"] and "plugin.json" not in empty.errors[0]["message"]

    def test_root_plugin_json_is_not_read(self, tmp_path: Path) -> None:
        """[LOGIC] #3274 AC-2: root の ``plugin.json`` だけの repo は ``manifest_missing``。移す先を案内する。"""
        path = _write_plugin(tmp_path, "duediligence", None)
        (path / "plugin.json").write_text(json.dumps(V2_ROOT_MANIFEST), encoding="utf-8")
        (entry,) = plugin_store.discover(tmp_path)
        assert (entry.status, entry.detail_code) == ("invalid", "manifest_missing")
        assert "plugin.json" in entry.errors[0]["message"] and MANIFEST_PATH in entry.errors[0]["message"]

    def test_name_must_match_the_placement(self, tmp_path: Path) -> None:
        _write_plugin(tmp_path, "other", REAL_MANIFEST)
        (entry,) = plugin_store.discover(tmp_path)
        assert (entry.detail_code, _keys(entry.errors)) == ("manifest_invalid", ["name"])

    def test_explicit_name_judges_a_staging_dir_by_its_destination(self, tmp_path: Path) -> None:
        """``plugin add`` は配置前の一時 dir を配置先の名前で 1 回だけ判定する。"""
        staging = _write_plugin(tmp_path, ".staging-x", REAL_MANIFEST)
        entry = plugin_store.inspect_entry(staging, name="duediligence")
        assert (entry.name, entry.status) == ("duediligence", "installed")
        assert plugin_store.inspect_entry(staging).detail_code == "manifest_invalid"

    def test_dangling_link_and_staging_dirs(self, tmp_path: Path) -> None:
        """先の消えた link は discover で invalid。作業中の ``.staging-*`` は列挙しない。"""
        (tmp_path / ".staging-abc").mkdir()
        make_symlink(tmp_path / "duediligence", tmp_path / "gone", target_is_directory=True)
        (entry,) = plugin_store.discover(tmp_path)
        assert (entry.kind, entry.phase, entry.detail_code) == ("link", "discover", "link_target_missing")

    def test_lifecycle_records_stop_at_the_failed_phase(self, tmp_path: Path) -> None:
        make_symlink(tmp_path / "dangling", tmp_path / "gone", target_is_directory=True)
        (entry,) = plugin_store.discover(tmp_path)
        records = plugin_store.entry_lifecycle(entry)
        assert [(r["event"], r["payload"]["phase"], r["payload"]["outcome"]) for r in records] == [
            ("plugin_lifecycle", "discover", "failed")
        ]
        assert records[0]["payload"]["detail_code"] == "link_target_missing"
        assert records[0]["level"] == "error"


class TestGitFiles:
    def _repo(self, tmp_path: Path) -> Path:
        checkout = tmp_path / "checkout"
        (checkout / ".git" / "refs" / "heads").mkdir(parents=True)
        return checkout

    def test_detached_head(self, tmp_path: Path) -> None:
        checkout = self._repo(tmp_path)
        (checkout / ".git" / "HEAD").write_text("a" * 40 + "\n", encoding="utf-8")
        assert plugin_store.read_revision(checkout) == "a" * 40

    def test_symbolic_head_loose_and_packed(self, tmp_path: Path) -> None:
        checkout = self._repo(tmp_path)
        (checkout / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (checkout / ".git" / "packed-refs").write_text(f"# pack-refs\n{'b' * 40} refs/heads/main\n", encoding="utf-8")
        assert plugin_store.read_revision(checkout) == "b" * 40
        (checkout / ".git" / "refs" / "heads" / "main").write_text("c" * 40 + "\n", encoding="utf-8")
        assert plugin_store.read_revision(checkout) == "c" * 40

    def test_gitfile_with_commondir(self, tmp_path: Path) -> None:
        """worktree の ``.git`` は ``gitdir:`` のファイルで、branch の ref は common dir 側にある。"""
        common = tmp_path / "main.git"
        (common / "refs" / "heads").mkdir(parents=True)
        (common / "refs" / "heads" / "dev").write_text("d" * 40, encoding="utf-8")
        (common / "config").write_text('[remote "origin"]\n\turl = https://example.test/x.git\n', encoding="utf-8")
        gitdir = common / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        (gitdir / "HEAD").write_text("ref: refs/heads/dev\n", encoding="utf-8")
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        checkout = tmp_path / "wt"
        checkout.mkdir()
        (checkout / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        assert plugin_store.read_revision(checkout) == "d" * 40
        assert plugin_store.read_origin_url(checkout) == "https://example.test/x.git"

    def test_no_git(self, tmp_path: Path) -> None:
        assert plugin_store.read_revision(tmp_path) is None
        assert plugin_store.read_origin_url(tmp_path) is None

    @pytest.mark.parametrize(
        "url",
        [
            r"C:\Users\example\repo",
            r"C:\a space\repo",
            'https://user:token@example.test/a#b;"c',
            "ssh://git@example.test/repo.git",
            "git@example.test:org/repo.git",
            "file:///tmp/my repo",
            " leading and trailing ",
        ],
    )
    def test_origin_matches_git_config(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
        checkout = self._repo(tmp_path)
        config = checkout / ".git" / "config"
        subprocess.run(["git", "config", "--file", str(config), "remote.origin.url", url], check=True)
        expected = subprocess.run(
            ["git", "config", "--file", str(config), "--get", "remote.origin.url"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.removesuffix("\n")
        monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("unexpected subprocess"))
        assert plugin_store.read_origin_url(checkout) == expected
        if "user:token@" in url:
            masked = plugin_store.redact_credentials(expected)
            assert masked is not None and "token" not in masked

    @pytest.mark.parametrize("raw", ['"https://user:secret@example.test', r"https://example.test/\q"])
    def test_malformed_origin_is_not_returned(self, tmp_path: Path, raw: str) -> None:
        checkout = self._repo(tmp_path)
        (checkout / ".git" / "config").write_text(f'[remote "origin"]\nurl = {raw}\n', encoding="utf-8")
        assert plugin_store.read_origin_url(checkout) is None


class TestBuildPlugins:
    def test_lists_every_entry_without_schema_validation(self, tmp_path: Path) -> None:
        """[LOGIC] AC-7: ``{name, version, revision, plugin_api, kind}``。型の合わない値は None。"""
        good = _write_plugin(tmp_path, "duediligence", REAL_MANIFEST)
        (good / ".git").mkdir()
        (good / ".git" / "HEAD").write_text("e" * 40, encoding="utf-8")
        _write_plugin(tmp_path, "weird", {"version": 3, "requires": {"plugin_api": "1"}})
        plugins, error = plugin_store.build_plugins(tmp_path)
        assert error is None
        assert plugins == [
            {"name": "duediligence", "version": "0.2.0", "revision": "e" * 40, "plugin_api": 3, "kind": "clone"},
            {"name": "weird", "version": None, "revision": None, "plugin_api": None, "kind": "clone"},
        ]

    def test_absent_root_is_empty(self, tmp_path: Path) -> None:
        assert plugin_store.build_plugins(tmp_path / "absent") == ([], None)

    def test_unreadable_root_is_recorded_not_raised(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-7: confined 子（置き場が読めない）は ``plugins: None`` と理由。"""

        def _deny(_root: Path | None = None) -> list[Path]:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(plugin_store, "iter_entry_paths", _deny)
        plugins, error = plugin_store.build_plugins(tmp_path)
        assert plugins is None
        assert error is not None and error.startswith("PermissionError")


class TestDoctorRows:
    def test_rows_show_detail_code_and_key(self, tmp_path: Path) -> None:
        """[LOGIC] AC-2: doctor env の人間向け表示にも detail_code とキー名が出る。"""
        data = copy.deepcopy(REAL_MANIFEST)
        data["surprise"] = 1
        _write_plugin(tmp_path, "duediligence", data)
        report = plugin_store.probe_plugins(tmp_path)
        text = "\n".join(value for _key, value in plugin_store.plugin_rows(report))
        assert "manifest_invalid" in text
        assert "surprise" in text

    def test_rows_show_suggestion_counts_of_installed(self, tmp_path: Path) -> None:
        _write_plugin(tmp_path, "duediligence", REAL_MANIFEST)
        report = plugin_store.probe_plugins(tmp_path)
        assert report["plugins"][0]["suggestions"] == REAL_SUGGESTIONS
        text = "\n".join(value for _key, value in plugin_store.plugin_rows(report))
        assert "suggestions=husky×1" in text

    def test_rows_say_not_installed(self, tmp_path: Path) -> None:
        report = plugin_store.probe_plugins(tmp_path / "absent")
        assert report["root_exists"] is False
        assert any("未導入" in value for _key, value in plugin_store.plugin_rows(report))
