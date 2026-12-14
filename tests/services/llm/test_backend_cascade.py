"""LLM backend の既定を設定カスケードから解決する（#2037）。

``factory.resolve`` は backend 名を**受け取るだけ**で設定を読まない。読むのは
``resolve_backend_name`` で、呼ぶのは CLI 境界だけである（confined 子は
``~/.doggies/config/`` を読めないので、子の中で解決すると親と食い違う。#1598/#1646）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from doggies.domain.common.ports import StageContext

from doggies.commands.project_settings import SettingsKeyError, get_value, set_value
from doggies.models.settings import SCHEMA_VERSION, Settings
from doggies.services.llm import factory
from tests.services.llm.test_factory import _StubContext
from doggies.paths import user_config_dir


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    h = tmp_path / "home"
    (user_config_dir(h)).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    return h


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


class TestResolveBackendName:
    def test_unset_falls_back_to_claude_default(self, home, tmp_path):
        """[LOGIC] AC-9: どの層にも宣言が無ければ最終既定 claude、由来は default。"""
        assert factory.resolve_backend_name(tmp_path / "proj") == ("claude", "default")

    def test_user_layer_is_used(self, home, tmp_path):
        """[LOGIC] AC-4: user 層の宣言が効き、由来は user。"""
        _write(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        assert factory.resolve_backend_name(tmp_path / "proj") == ("codex", "user")

    def test_project_layer_beats_user_layer(self, home, tmp_path):
        """[LOGIC] AC-10: 近い層が勝ち、由来もその層になる。

        案件側で「この案件は claude で回す」と宣言できることが、個人の既定を codex に
        してもよい前提になっている（codex 非対応 stage を持つ案件が存在するため）。
        """
        _write(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        proj = tmp_path / "proj"
        _write(proj / ".doggies" / "settings.json", {"llm": {"backend": "claude"}})
        assert factory.resolve_backend_name(proj) == ("claude", "project")

    def test_empty_string_is_treated_as_unset(self, home, tmp_path):
        """[LOGIC] 空文字は「宣言なし」。層をまたいでフォールバックする。"""
        _write(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        proj = tmp_path / "proj"
        _write(proj / ".doggies" / "settings.json", {"llm": {"backend": ""}})
        assert factory.resolve_backend_name(proj) == ("codex", "user")


class TestEnsureBackendSupports:
    """verb が回す stage を**開始前に**検査する（決定 D-3）。"""

    def test_passes_for_supported_stage(self):
        """[LOGIC] codex 対応 stage は通る。"""
        from doggies.services.llm.manifest import load_stage_manifest

        factory.ensure_backend_supports([load_stage_manifest("chat-title")], backend_name="codex", source="user")

    def test_accepts_husky_common_safety_guarantees(self):
        from doggies.services.llm.manifest import load_stage_manifest

        factory.ensure_backend_supports([load_stage_manifest("husky-chat")], backend_name="codex", source="user")

    def test_user_codex_and_real_husky_manifest_resolve_together(self, home, tmp_path):
        """[LOGIC] #2368 AC-9: do not hide the real limits behind a hand-made spec."""
        from doggies.services.llm.manifest import load_stage_manifest

        _write(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        backend, source = factory.resolve_backend_name(tmp_path / "project")
        assert (backend, source) == ("codex", "user")
        spec = load_stage_manifest("husky-chat")
        assert spec.execution_limits is not None
        factory.ensure_backend_supports([spec], backend_name=backend, source=source)

    def test_rejects_unsupported_stage_with_source_and_remedy(self):
        """[LOGIC] AC-7: 非対応 stage は落ち、由来層と回避手段の**両方**がメッセージに載る。

        既定値由来で backend が決まる世界では、利用者は ``--backend`` を打っていない。
        「なぜ codex なのか」「どこを直せば戻せるか」が無いメッセージは、その利用者にとって
        原因不明のエラーにしかならない。
        """
        from doggies.services.llm.manifest import load_stage_manifest

        spec = load_stage_manifest("shepherd-correct")
        unsupported = replace(spec, models=replace(spec.models, codex=None))
        with pytest.raises(factory.IncompatibleBackendError) as excinfo:
            factory.ensure_backend_supports([unsupported], backend_name="codex", source="user")
        message = str(excinfo.value)
        assert "shepherd-correct" in message
        assert "user 層" in message
        assert "--backend claude" in message
        assert "doggies settings set llm.backend claude" in message

    def test_real_shepherd_correct_is_supported(self):
        """Codex 対応の議事録修正は、設定カスケードの入口でも通る。"""
        from doggies.services.llm.manifest import load_stage_manifest

        factory.ensure_backend_supports([load_stage_manifest("shepherd-correct")], backend_name="codex", source="user")

    def test_flag_source_says_so(self):
        """[LOGIC] ``--backend`` 明示時は「フラグで明示されている」と言う（層の話をしない）。"""
        from doggies.services.llm.manifest import load_stage_manifest

        spec = load_stage_manifest("shepherd-correct")
        unsupported = replace(spec, models=replace(spec.models, codex=None))
        with pytest.raises(factory.IncompatibleBackendError) as excinfo:
            factory.ensure_backend_supports([unsupported], backend_name="codex", source="flag")
        assert "--backend フラグで明示" in str(excinfo.value)


class TestLlmBackendSetting:
    def test_set_writes_user_layer_by_default(self, home, tmp_path):
        """[LOGIC] AC-1: ``llm.backend`` の既定層は user（個人の好み）。"""
        path = set_value(tmp_path / "proj", "llm.backend", "codex")
        assert path == user_config_dir(home) / "settings.json"
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "schema_version": SCHEMA_VERSION,
            "llm": {"backend": "codex"},
        }

    def test_get_reads_it_back(self, home, tmp_path):
        """[LOGIC] AC-2。"""
        set_value(tmp_path / "proj", "llm.backend", "codex")
        assert get_value(tmp_path / "proj", "llm.backend", layer="user") == "codex"

    def test_invalid_value_is_rejected_without_writing(self, home, tmp_path):
        """[LOGIC] AC-3: 不正値は弾き、**ファイルを書き換えない**。"""
        target = user_config_dir(home) / "settings.json"
        _write(target, {"llm": {"backend": "claude"}})
        with pytest.raises(SettingsKeyError) as excinfo:
            set_value(tmp_path / "proj", "llm.backend", "gpt5")
        assert "claude, codex" in str(excinfo.value)
        assert json.loads(target.read_text(encoding="utf-8")) == {"llm": {"backend": "claude"}}

    def test_unknown_keys_survive_the_write(self, home, tmp_path):
        """[LOGIC] #2062 との合流点: 既定を書いても未知キーが消えない。

        これが成り立たないと、``settings set llm.backend`` を初めて叩いた瞬間に
        利用者の token が消える（#2062 が直した経路をそのまま通るため）。
        """
        # doggies が**一度も所有したことがない** key を使う。撤去済み key（SLACK_APP_TOKEN 等）は
        # #2086 で「読み捨てて二度と書かない」側へ移ったので、保全の例には使えない。
        target = user_config_dir(home) / "settings.json"
        _write(target, {"env": {"ACME_CRM_TOKEN": "acme-keep"}, "my_own_block": {"a": 1}})
        set_value(tmp_path / "proj", "llm.backend", "codex")
        written = json.loads(target.read_text(encoding="utf-8"))
        assert written["env"]["ACME_CRM_TOKEN"] == "acme-keep"
        assert written["my_own_block"] == {"a": 1}
        assert written["llm"] == {"backend": "codex"}


class TestSettingsModel:
    def test_round_trip_and_merge(self):
        """[LOGIC] ``llm`` ブロックが round-trip し、closer が勝つ。"""
        near = Settings.from_dict({"llm": {"backend": "claude"}})
        far = Settings.from_dict({"llm": {"backend": "codex"}})
        assert near.to_dict()["llm"] == {"backend": "claude"}
        assert near.merge(far).llm.backend == "claude"
        assert Settings().merge(far).llm.backend == "codex"

    def test_omitted_when_unset(self):
        """[LOGIC] 未設定なら ``llm`` を書かない（既定値だけのファイルを膨らませない）。"""
        assert "llm" not in Settings().to_dict()


class TestResolutionIsObservable:
    """「なぜこの backend で走ったか」を事後にログだけで特定できること（観測性の原則）。"""

    def _spec(self):
        from doggies.services.llm.manifest import load_stage_manifest

        # This class tests backend-source telemetry, not Husky's limit
        # capability gate. Keep its historical cross-backend fixture neutral.
        return replace(load_stage_manifest("husky-chat"), execution_limits=None)

    def _rows(self, runlog) -> list[dict]:
        events = runlog.events_path
        if not events.exists():
            return []
        return [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_emits_backend_and_source_once_per_run(self, tmp_path, monkeypatch):
        """[LOGIC] AC-11: ``llm_backend_resolved`` が backend と由来層を載せて 1 行だけ出る。

        ``resolve`` は stage ごとに呼ばれるので、抑えないと同じ行が並ぶ。
        """
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(factory, "_logged_stages", set())
        factory.set_backend_source("user")
        with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as runlog:
            factory.resolve(
                self._spec(),
                ctx=cast(StageContext, _StubContext(_cwd=str(tmp_path), _model="gpt-5.4")),
                backend_name="codex",
            )
            factory.resolve(
                self._spec(),
                ctx=cast(StageContext, _StubContext(_cwd=str(tmp_path), _model="gpt-5.4")),
                backend_name="codex",
            )
            rows = [r for r in self._rows(runlog) if r["event"] == "llm_backend_resolved"]
        assert len(rows) == 1
        assert rows[0]["payload"]["backend"] == "codex"
        assert rows[0]["payload"]["source"] == "user"
        assert rows[0]["payload"]["model"] == "gpt-5.4"
        assert rows[0]["payload"]["effort"] is None
        assert rows[0]["payload"]["effort_source"] == "provider_default"

    def test_emits_on_the_happy_path_too(self, tmp_path, monkeypatch):
        """[LOGIC] 正常時も書く。「なぜ claude だったのか」も同じ行で答えられるようにする。"""
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(factory, "_logged_stages", set())
        factory.set_backend_source("default")
        with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as runlog:
            factory.resolve(
                self._spec(), ctx=cast(StageContext, _StubContext(_cwd=str(tmp_path))), backend_name="claude"
            )
            rows = [r for r in self._rows(runlog) if r["event"] == "llm_backend_resolved"]
        assert rows and rows[0]["payload"] == {
            "backend": "claude",
            "backend_source": "default",
            "effort": None,
            "effort_source": "provider_default",
            "model": "opus",
            "model_source": "runtime",
            "source": "default",
        }

    def test_confined_child_defaults_to_flag(self):
        """[LOGIC] CLI 境界が由来を置いていなければ ``flag``。

        confined 子は親が解決済みの名前を ``--backend`` で受け取り、設定カスケードを
        読めない（#1598/#1646）。子にとって「フラグで来た」は嘘ではなく事実である。
        子プロセスは ContextVar を引き継がないので、既定値がそのまま効く。
        """
        assert factory._backend_source.get() is not None
        assert factory._backend_source.__class__.__name__ == "ContextVar"
        # 新しいプロセス相当＝ContextVar 未設定時の既定値を直接見る。
        import contextvars

        ctx = contextvars.Context()
        assert ctx.run(lambda: factory._backend_source.get()) == "flag"


class TestConfinedChildDoesNotReadSettings:
    def test_asset_roots_do_not_include_user_config(self):
        """[LOGIC] AC-15: confined 子に ``~/.doggies/config/`` を開けていない。

        解決を CLI 境界（= confined 化する前の親）でやる設計の裏返し。ここを grant で
        解決すると、#1598 が env から塞いだ egress 資格情報をファイル経由で子に渡すことに
        なる（``services/config.py::_append_layer`` の docstring が「grant で解決しては
        ならない」と明記している）。
        """
        from doggies import assets

        roots = [str(r) for r in assets.own_asset_roots(runtime_root=Path("/tmp/doggies-runtime"))]
        config = user_config_dir()
        assert not any(config == Path(r) or config.is_relative_to(r) or Path(r).is_relative_to(config) for r in roots)


class TestSettingsCli:
    """``doggies settings``（user 層専用のトップレベル入口）。"""

    def _run(self, home, *args):
        from click.testing import CliRunner

        from doggies.cli import cli

        return CliRunner().invoke(cli, list(args))

    def test_set_get_list_round_trip(self, home, tmp_path):
        """[LOGIC] AC-1 / AC-2: ``DIR`` を取らずに user 層へ書き、読み戻せる。"""
        assert self._run(home, "settings", "set", "llm.backend", "codex").exit_code == 0
        target = user_config_dir(home) / "settings.json"
        assert json.loads(target.read_text(encoding="utf-8")) == {
            "schema_version": SCHEMA_VERSION,
            "llm": {"backend": "codex"},
        }
        assert self._run(home, "settings", "get", "llm.backend").output.strip() == "codex"
        assert "llm.backend = codex" in self._run(home, "settings", "list").output

    def test_invalid_value_exits_nonzero(self, home, tmp_path):
        """[LOGIC] AC-3。"""
        result = self._run(home, "settings", "set", "llm.backend", "gpt5")
        assert result.exit_code == 1
        assert "claude, codex" in result.output

    def test_unknown_keys_are_not_listed(self, home, tmp_path):
        """[LOGIC] AC-11(#2062 系): 未知キーは保全するが**列挙はしない**。

        ``FIELDS`` に無い key は ``secret`` フラグを持てず、列挙するとマスク判定ができずに
        平文表示になる（#1326 が塞いだ穴）。保全と可視化は別要求である。
        """
        target = user_config_dir(home) / "settings.json"
        _write(target, {"env": {"MY_SECRET_TOKEN": "s3cr3t"}})
        output = self._run(home, "settings", "list").output
        assert "s3cr3t" not in output
        assert "MY_SECRET_TOKEN" not in output


class TestPreflightAtCliBoundary:
    """codex 非対応 verb は 1 工程も走らずに落ちる（決定 D-3）。"""

    def test_doberman_reframe_codex_passes_preflight(self, home, tmp_path):
        """Doberman の Codex は入口の capability 判定を通る。"""
        from click.testing import CliRunner

        from doggies.cli import cli

        _write(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        result = CliRunner().invoke(cli, ["doberman", "chat", str(tmp_path)])
        assert result.exit_code != 2
        assert "requires_custom_tools" not in result.output

    def test_explicit_claude_flag_passes_preflight(self, home, tmp_path):
        """[LOGIC] AC-6: ``--backend claude`` を明示すれば preflight を通る（先へ進んで別の理由で止まる）。"""
        from click.testing import CliRunner

        from doggies.cli import cli

        _write(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        result = CliRunner().invoke(cli, ["doberman", "chat", "--backend", "claude", str(tmp_path / "missing")])
        assert result.exit_code != 2
        assert "StageModelConfig" not in result.output

    def test_husky_codex_passes_static_preflight(self):
        """The real manifest no longer fails before the pinned runtime probe."""
        from doggies.services.llm.manifest import load_stage_manifest

        factory.ensure_backend_supports([load_stage_manifest("husky-chat")], backend_name="codex", source="flag")
