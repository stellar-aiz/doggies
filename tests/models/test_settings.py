"""Tests for models/settings.py — Settings (settings.json) parsing."""

from __future__ import annotations

import json

import pytest

from doggies.models.settings import (
    SCHEMA_VERSION,
    ProjectScope,
    ProjectType,
    Settings,
    SpecConfig,
)


class TestSettings:
    def test_from_dict(self):
        data = {"myself": {"email": "xoxb-123"}}
        settings = Settings.from_dict(data)
        assert settings.myself_email == "xoxb-123"

    def test_from_dict_tolerates_retired_env_keys(self):
        """[LOGIC] AC-7 (#1557) / AC-12 (#2062): 撤去済み GEMINI_API_KEY が残っていても壊れず、消えない。

        ``from_dict`` は env から既知キーを拾い、残りは ``_extra`` へ退避する。他の設定が
        従来どおり解決される（#1557、マイグレーション不要）ことに加え、**保存し直しても
        未知キーが消えない**（#2062）ことまでを固定する。読みの寛容さと書きの保全は別物で、
        #1557 当時は前者しか検査しておらず、後者が欠けていたために実ファイルから
        token が消える事故になっていた。
        """
        data = {
            "env": {
                "GEMINI_API_KEY": "AIza-legacy",
                "ESTAT_APP_ID": "estat-1",  # 内蔵の欄ではなくなった（#2321）。未知キーとして保全される
            },
            "org_root": "/org",
            "myself": {"email": "me@example.com"},
        }
        settings = Settings.from_dict(data)
        assert settings.myself_email == "me@example.com"
        # #2086: 撤去済みの自前キーは読み捨てて**書き戻さない**（GEMINI_API_KEY は #1557、
        # org_root は #1313 でそれぞれ消費者が消えた）。同じファイル内の現役設定は従来どおり
        # 解決される（#1557 のマイグレーション不要という性質は保つ）。
        written = settings.to_dict()
        assert "GEMINI_API_KEY" not in written.get("env", {})
        assert "org_root" not in written
        assert written["env"]["ESTAT_APP_ID"] == "estat-1"  # 未知キーは消さない（#2062）

    @pytest.mark.parametrize("value", [True, False])
    def test_removed_live_transcription_setting_is_named_ignored_and_never_written(self, value):
        """[LOGIC] #3185: ``whisper.realtime_transcription`` は読み捨て、値ではなく名前だけを積み、書き戻さない。"""
        settings = Settings.from_dict(
            {"schema_version": SCHEMA_VERSION, "whisper": {"system_audio": False, "realtime_transcription": value}}
        )
        assert settings.ignored_settings == ["whisper.realtime_transcription"]
        assert settings.whisper.system_audio is False  # 同じ節の現役の設定は効く
        assert "realtime_transcription" not in settings.to_dict()["whisper"]
        assert settings.extra_value(("whisper", "realtime_transcription")) is None  # 所有パス: _extra へ回らない
        assert Settings.from_dict({"whisper": {"system_audio": True}}).ignored_settings == []

    def test_recorded_retired_settings_have_one_definition_and_are_owned(self):
        """[LOGIC] #3185: 記録する撤去済みキーは ``_IGNORED_PATHS`` だけに書き、所有パスはそれを含めて作る。

        ほかの撤去済みキー（``project.cadence``・``env.MS_GRAPH_*`` など）は読み捨てるだけで記録しない。
        """
        from doggies.models import settings as settings_mod

        assert settings_mod._IGNORED_PATHS == (
            ("whisper", "realtime_transcription"),
            ("env", "GOOGLE_MEET_STORAGE_STATE_PATH"),
        )
        assert all(settings_mod._OWNED_PATHS.count(path) == 1 for path in settings_mod._IGNORED_PATHS)
        retired_only = {"project": {"cadence": "weekly"}, "env": {"MS_GRAPH_CLIENT_ID": "x"}}
        loaded = Settings.from_dict({"schema_version": SCHEMA_VERSION, **retired_only})
        assert loaded.ignored_settings == []
        assert "cadence" not in loaded.to_dict().get("project", {})

    def test_to_json_roundtrip(self):
        settings = Settings(myself_email="xoxb-t")
        json_str = settings.to_json()
        data = json.loads(json_str)
        restored = Settings.from_dict(data)
        assert restored.myself_email == "xoxb-t"

    def test_from_file(self, tmp_path):
        path = tmp_path / "settings.json"
        data = {"myself": {"email": "tok"}}
        path.write_text(json.dumps(data))
        settings = Settings.from_file(path)
        assert settings.myself_email == "tok"

    def test_save_user_writes_utf8_strict_decodable(self, tmp_path):
        """AC-1 (#1935): 日本語値を含む settings.json は UTF-8 厳密デコードで読める。

        以前は ``write_text()`` が encoding 未指定で、ja-JP Windows（cp932）では
        cp932 バイトで書かれ、UTF-8 前提の読み手（desktop 等）が壊れていた。
        """
        path = tmp_path / "settings.json"
        Settings(myself_names=["山田"]).save_user(path)

        # 生バイトが UTF-8 として厳密デコードできることを直接確認する（locale 非依存）。
        text = path.read_bytes().decode("utf-8")
        assert json.loads(text)["myself"]["names"] == ["山田"]

    def test_save_user_emoji_roundtrip(self, tmp_path):
        """AC-2 (#1935): CP932 に無い文字（絵文字）でも保存が失敗せず、読み戻しで値が一致する。

        以前は encoding 未指定の ``write_text()`` が ja-JP Windows のロケール
        （cp932）で符号化しようとし、``UnicodeEncodeError`` で保存自体がクラッシュしていた。
        """
        path = tmp_path / "settings.json"
        Settings(myself_names=["🐕"]).save_user(path)  # 例外を投げないこと自体が AC-2 の検証点。

        restored = Settings.from_file(path)
        assert restored.myself_names == ["🐕"]

    def test_from_file_falls_back_to_cp932_for_legacy_file(self, tmp_path):
        """AC-3 (#1935): #1935 以前に cp932 で保存された既存ファイルも読める（後方互換）。

        legacy ファイルは実際の serializer（``to_json``）で作った上で cp932 バイト列に
        エンコードし直す。手書き JSON は実 schema と乖離しうるため使わない。
        """
        path = tmp_path / "settings.json"
        legacy_json = Settings(myself_names=["山田"]).to_json()
        path.write_bytes(legacy_json.encode("cp932"))

        restored = Settings.from_file(path)
        assert restored.myself_names == ["山田"]

    def test_removed_google_meet_storage_state_path_is_named_ignored_and_never_written(self):
        """[LOGIC] #3506: ``env.GOOGLE_MEET_STORAGE_STATE_PATH`` は読み捨て、名前だけを積み、書き戻さない。

        ログイン済みのセッションは connector が持つようになった。Shepherd は名前を見て削除を案内する。
        """
        settings = Settings.from_dict({"env": {"GOOGLE_MEET_STORAGE_STATE_PATH": "/p/.doggies/state.json"}})
        assert settings.ignored_settings == ["env.GOOGLE_MEET_STORAGE_STATE_PATH"]
        assert "env" not in settings.to_dict()
        assert settings.extra_value(("env", "GOOGLE_MEET_STORAGE_STATE_PATH")) is None
        near = Settings.from_dict({"env": {"GOOGLE_MEET_STORAGE_STATE_PATH": "/x.json"}})
        assert near.merge(Settings()).ignored_settings == ["env.GOOGLE_MEET_STORAGE_STATE_PATH"]

    def test_ignores_retired_models(self):
        data = {
            "myself": {"email": "t"},
            "models": {
                "shepherd": {
                    "profiles": {"default": {"pre_meeting": "opus"}},
                    "active": "default",
                }
            },
        }
        settings = Settings.from_dict(data)
        assert "models" not in settings.to_dict()

    def test_to_dict_omits_both_env_and_org_for_empty_settings(self):
        d = Settings().to_dict()
        assert "env" not in d
        assert "org" not in d


class TestSettingsMerge:
    def test_closer_scalar_wins(self):
        closer = Settings(myself_email="close")
        farther = Settings(myself_email="far")
        merged = closer.merge(farther)
        assert merged.myself_email == "close"


class TestSettingsProjectScope:
    def test_from_dict_missing_project_defaults_to_empty(self):
        s = Settings.from_dict({})
        assert s.project == ProjectScope()

    def test_to_dict_omits_project_when_default(self):
        assert "project" not in Settings().to_dict()

    def test_retired_slack_keys_survive_round_trip(self):
        """[LOGIC] #2495: Slack を connector に移した後も旧キーを読み捨てず書き戻す（connector の legacy が読む）。"""
        data = {
            "env": {"SLACK_BOT_USER_OAUTH_TOKEN": "xoxb-old"},
            "project": {"slack": {"channel": {"id": "C1"}}, "type": "strategy"},
        }
        s = Settings.from_dict(data)
        assert s.extra_value(("env", "SLACK_BOT_USER_OAUTH_TOKEN")) == "xoxb-old"
        assert s.extra_value(("project", "slack", "channel", "id")) == "C1"
        written = s.to_dict()
        assert written["env"] == {"SLACK_BOT_USER_OAUTH_TOKEN": "xoxb-old"}
        assert written["project"] == {"slack": {"channel": {"id": "C1"}}, "type": "strategy"}

    def test_exclude_secrets_argument_is_gone(self):
        """[LOGIC] AC-8 (#2086): ``to_dict`` / ``to_json`` から ``exclude_secrets`` を撤去した。

        本番の呼び出し元が 1 つも無いまま残っており（``_save_layer`` / ``save_user`` は
        どちらも素の ``to_json()`` を呼ぶ）、引数だけあると「org 層へ書くときは secret が
        落ちる」という**存在しない保証**を読み手に信じさせる。secret を同期層へ書かせない
        実際のガードは ``project_settings.set_value`` の ``--layer project --force``
        二重明示である（#1318）。
        """
        settings = Settings(myself_email="xoxb-t")
        with pytest.raises(TypeError):
            settings.to_dict(exclude_secrets=True)  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            settings.to_json(exclude_secrets=True)  # type: ignore[call-arg]
        # 通常の書き出しは従来どおり値を含む（user 層の保存は変えていない）。
        assert settings.to_dict()["myself"]["email"] == "xoxb-t"


class TestSettingsLegacyRepositories:
    """#1532: 撤去済み ``project.repositories`` が残っていても黙って無視する（移行処理も警告も無い）。"""

    def test_from_dict_ignores_legacy_repositories_key(self):
        data = {
            "project": {
                "slack": {"channel": {"id": "C1"}},
                "repositories": {
                    "github.com/org/repo": {"url": "https://github.com/org/repo.git"},
                },
            }
        }
        s = Settings.from_dict(data)
        assert s.extra_value(("project", "slack", "channel", "id")) == "C1"  # 他のキーは残る
        assert not hasattr(s.project, "repositories")

    def test_to_dict_never_emits_repositories(self):
        s = Settings.from_dict({"project": {"repositories": {"github.com/o/r": {"url": "https://x.git"}}}})
        assert "repositories" not in s.to_dict().get("project", {})


class TestSettingsProjectTypeAndSkills:
    def test_from_dict_parses_type_and_skills(self):
        data = {"project": {"type": "strategy", "skills": ["strategy", "due_diligence"]}}
        s = Settings.from_dict(data)
        assert s.project.type is ProjectType.STRATEGY
        assert s.project.skills == [ProjectType.STRATEGY, ProjectType.DUE_DILIGENCE]

    def test_from_dict_unknown_type_falls_back_to_none(self):
        s = Settings.from_dict({"project": {"type": "unknown"}})
        assert s.project.type is None

    def test_from_dict_unknown_skills_are_dropped(self):
        s = Settings.from_dict({"project": {"skills": ["strategy", "unknown", "software_dev"]}})
        assert s.project.skills == [ProjectType.STRATEGY, ProjectType.SOFTWARE_DEV]

    def test_from_dict_skills_non_list_falls_back_to_empty(self):
        s = Settings.from_dict({"project": {"skills": "strategy"}})
        assert s.project.skills == []

    def test_from_dict_missing_fields_default_to_none_and_empty(self):
        s = Settings.from_dict({"project": {}})
        assert s.project.type is None
        assert s.project.skills == []

    def test_to_dict_emits_type_and_skills(self):
        s = Settings(
            project=ProjectScope(
                type=ProjectType.SOFTWARE_DEV,
                skills=[ProjectType.SOFTWARE_DEV, ProjectType.COST_REDUCTION],
            )
        )
        d = s.to_dict()
        assert d["project"]["type"] == "software_dev"
        assert d["project"]["skills"] == ["software_dev", "cost_reduction"]

    def test_to_dict_omits_when_unset(self):
        d = Settings().to_dict()
        assert "type" not in d.get("project", {})
        assert "skills" not in d.get("project", {})

    def test_round_trip(self):
        s = Settings(
            project=ProjectScope(
                type=ProjectType.DUE_DILIGENCE,
                skills=[ProjectType.DUE_DILIGENCE, ProjectType.STRATEGY],
            )
        )
        restored = Settings.from_dict(json.loads(s.to_json()))
        assert restored.project.type is ProjectType.DUE_DILIGENCE
        assert restored.project.skills == [ProjectType.DUE_DILIGENCE, ProjectType.STRATEGY]

    def test_merge_closer_type_wins(self):
        closer = Settings(project=ProjectScope(type=ProjectType.STRATEGY))
        farther = Settings(project=ProjectScope(type=ProjectType.SOFTWARE_DEV))
        merged = closer.merge(farther)
        assert merged.project.type is ProjectType.STRATEGY

    def test_merge_empty_closer_type_falls_through(self):
        closer = Settings()
        farther = Settings(project=ProjectScope(type=ProjectType.SOFTWARE_DEV))
        merged = closer.merge(farther)
        assert merged.project.type is ProjectType.SOFTWARE_DEV

    def test_merge_skills_replaces_when_closer_non_empty(self):
        closer = Settings(project=ProjectScope(skills=[ProjectType.STRATEGY]))
        farther = Settings(project=ProjectScope(skills=[ProjectType.SOFTWARE_DEV, ProjectType.DUE_DILIGENCE]))
        merged = closer.merge(farther)
        assert merged.project.skills == [ProjectType.STRATEGY]

    def test_merge_skills_falls_through_when_closer_empty(self):
        closer = Settings()
        farther = Settings(project=ProjectScope(skills=[ProjectType.SOFTWARE_DEV]))
        merged = closer.merge(farther)
        assert merged.project.skills == [ProjectType.SOFTWARE_DEV]


class TestSpecConfig:
    """#839: settings.json の ``spec`` ブロック（運用モード）。

    ``services``（サービス単位の可否）は #2086 で撤去した。``service_disabled()`` の
    呼び出しが 1 件も無いまま残っていたため。実際に効いているのは ``is_trial`` 1 つで、
    消費者も ``commands/shepherd/broadcast.py`` の 1 箇所だけである。
    """

    def test_default_is_not_trial(self):
        """spec を書かない既定では通常運用 = 後方互換。"""
        settings = Settings.from_dict({"myself": {"email": "t"}})
        assert settings.spec == SpecConfig()
        assert settings.spec.is_trial is False

    def test_roundtrip(self):
        original = Settings(spec=SpecConfig(mode="trial"))
        restored = Settings.from_dict(json.loads(original.to_json()))
        assert restored.spec == original.spec

    def test_retired_services_key_is_dropped(self):
        """[LOGIC] AC-4 (#2086): 既存ファイルに残る ``spec.services`` は読み捨てて書き戻さない。"""
        s = Settings.from_dict({"spec": {"mode": "trial", "services": {"github": "disabled"}}})
        assert s.to_dict()["spec"] == {"mode": "trial"}

    def test_to_dict_omits_spec_when_empty(self):
        assert "spec" not in Settings().to_dict()

    def test_merge_inherits_spec_from_farther(self):
        merged = Settings().merge(Settings(spec=SpecConfig(mode="trial")))
        assert merged.spec.is_trial is True

    def test_merge_closer_spec_wins(self):
        merged = Settings(spec=SpecConfig(mode="trial")).merge(Settings(spec=SpecConfig(mode="")))
        assert merged.spec.is_trial is True


class TestUnknownKeyPassthrough:
    """doggies が所有しないキーを round-trip で保全する（#2062）。

    ``Settings`` は dataclass のフィールドから JSON を組み立て直すため、``from_dict`` が
    拾わなかったキーは保存のたびに消えていた。``_OWNED_PATHS`` を明示し、生 dict から
    それを除いた残りを ``_extra`` に退避することで塞ぐ。
    """

    def test_env_unknown_keys_survive_round_trip(self):
        """[LOGIC] AC-1: env の未知キーが round-trip で残る。"""
        # doggies が**一度も所有したことがない** key を使う。撤去済み key（GEMINI_API_KEY 等）は
        # #2086 で「読み捨てて二度と書かない」側に移ったので、ここの例には使えない。
        data = {
            "env": {
                "ACME_CRM_TOKEN": "acme-unknown",
                "MY_OWN_API_KEY": "mine-unknown",
                "SOME_VENDOR_SECRET": "vendor-unknown",
            }
        }
        env = Settings.from_dict(data).to_dict()["env"]
        assert env == data["env"]

    def test_top_level_unknown_block_survives_round_trip(self):
        """[LOGIC] AC-2: top-level の未知ブロックが round-trip で残る。"""
        assert Settings.from_dict({"my_own_block": {"a": 1}}).to_dict()["my_own_block"] == {"a": 1}

    def test_unknown_keys_inside_known_blocks_survive(self):
        """[LOGIC] AC-3: 既知ブロックの**中**の未知キーも残る。

        深さで線を引く実装（top-level と env だけ保全する等）だと、線の向こう側で同じ
        消失が再発する。``_OWNED_PATHS`` 方式は深さに依存しない。
        """
        d = Settings.from_dict(
            {"whisper": {"model": "kotoba-v2", "my_flag": True}, "project": {"type": "strategy", "x": 1}}
        ).to_dict()
        assert d["whisper"]["my_flag"] is True
        assert d["project"]["x"] == 1
        assert d["project"]["type"] == "strategy"

    def test_unknown_llm_effort_is_preserved_but_not_owned(self):
        settings = Settings.from_dict({"llm": {"backend": "claude", "effort": "low"}})

        assert not hasattr(settings.llm, "effort")
        assert settings.to_dict()["llm"] == {"backend": "claude", "effort": "low"}

    def test_clearing_a_known_field_actually_removes_it(self):
        """[LOGIC] AC-4: 既知フィールドを空にすると出力から消える（生 dict の古い値が復活しない）。

        「生 dict に生成物を overlay する」実装だとここが壊れる（``to_dict`` が省略した値を
        生 dict 側が上書きし返して復活する）。``_extra`` から所有パスを**除去**しておくのが要点。
        """
        settings = Settings.from_dict({"myself": {"email": "old@example.com", "names": ["n"]}})
        settings.myself_email = ""
        assert settings.to_dict()["myself"] == {"names": ["n"]}

    def test_layer_merge_keeps_both_and_closer_wins(self):
        """[LOGIC] AC-6: 層をまたいだ未知キーが両方残り、同名は closer が勝つ。"""
        near = Settings.from_dict({"my": {"a": "project"}, "only_p": 1})
        far = Settings.from_dict({"my": {"a": "user", "b": "user"}, "only_u": 2})
        d = near.merge(far).to_dict()
        assert d["my"] == {"a": "project", "b": "user"}
        assert d["only_p"] == 1
        assert d["only_u"] == 2

    def test_extra_is_excluded_from_equality(self):
        """[LOGIC] AC-7: ``_extra`` は ``compare=False``。

        ``merge`` / ``to_dict`` は ``self.whisper != WhisperConfig()`` のような等価比較で
        「デフォルトか否か」を判定しているため、``_extra`` を比較対象に含めると
        「未知キーを持つだけでデフォルト扱いされなくなる」形で判定が壊れる。
        """
        assert Settings(_extra={"a": 1}) == Settings()

    def test_extra_is_excluded_from_repr(self):
        """[LOGIC] AC-8: ``_extra`` は ``repr=False``（未知キーに紛れた secret を repr へ出さない）。"""
        assert "s3cr3t" not in repr(Settings.from_dict({"env": {"MY_SECRET": "s3cr3t"}}))

    def test_no_empty_husk_left_behind(self):
        """[LOGIC] AC-9: 所有パス除去で空になった中間 dict を書き戻さない。"""
        assert Settings.from_dict({"myself": {"email": "t"}, "env": {"GEMINI_API_KEY": "x"}}).to_dict() == {
            "schema_version": SCHEMA_VERSION,
            "myself": {"email": "t"},
        }

    def test_generated_side_wins_on_hand_built_collision(self):
        """[LOGIC] 手組みで ``_extra`` と既知フィールドが衝突しても生成側が勝つ（防御的挙動）。"""
        s = Settings(myself_email="generated", _extra={"myself": {"email": "stale"}})
        assert s.to_dict()["myself"]["email"] == "generated"

    def test_file_round_trip_preserves_unknown_keys(self, tmp_path):
        """[LOGIC] AC-1 のファイル経路版: 読んで書いても未知キーが残る。"""
        path = tmp_path / "settings.json"
        original = {"env": {"UNKNOWN": "u"}, "myself": {"email": "t"}, "extra_block": [1, 2]}
        path.write_text(json.dumps(original), encoding="utf-8")
        path.write_text(Settings.from_file(path).to_json(), encoding="utf-8")
        # 版の stamp が付くのが唯一の差分（#2097）。未知キーはそのまま残る。
        assert json.loads(path.read_text(encoding="utf-8")) == {"schema_version": SCHEMA_VERSION, **original}


class TestSchemaVersion:
    """``schema_version`` の stamp と前進 migration チェーン（#2097 / 設計は #2064）。

    版が要るのは desktop を配布していて**端末ごとに doggies の版が混ざる**ためで、
    ここで固定するのは「混ざったときにどう壊れないか」である。
    """

    def test_unstamped_file_is_v1(self):
        """[LOGIC] AC-1: stamp の無いファイルは v1（doggies は長らく版を書いていなかった）。"""
        assert Settings.from_dict({}).source_version == 1

    def test_stamped_file_reports_its_version(self):
        """[LOGIC] AC-1: stamp があればその版を憶えている。"""
        assert Settings.from_dict({"schema_version": SCHEMA_VERSION}).source_version == SCHEMA_VERSION

    def test_broken_stamp_falls_back_to_v1(self):
        """[LOGIC] AC-1: 壊れた stamp（文字列・真偽値・0 以下）は v1 として読む。壊れても落ちない。"""
        for broken in ("2", True, 0, -1, None, {"n": 2}):
            assert Settings.from_dict({"schema_version": broken}).source_version == 1

    def test_v1_flat_whisper_is_migrated(self):
        """[LOGIC] AC-2: 旧フラット形式は ``whisper`` へ畳まれ、top-level には書き戻さない。

        ``model`` の値（旧 ``str`` 形式）は ``_coerce_whisper_model`` が空へ畳む（#2086）ので、
        ここで観測できるのは ``system_audio`` の移送である。
        """
        s = Settings.from_dict({"model": "small", "system_audio": False})
        assert s.whisper.system_audio is False
        out = s.to_dict()
        assert "model" not in out
        assert "system_audio" not in out
        assert out["whisper"] == {"system_audio": False}

    def test_nested_whisper_wins_over_legacy_flat(self):
        """[LOGIC] nested が既にあれば nested が正（旧 parser の優先順を migration が継ぐ）。"""
        s = Settings.from_dict({"whisper": {"system_audio": True}, "system_audio": False})
        assert s.whisper.system_audio is True
        assert "system_audio" not in s.to_dict()

    def test_to_dict_always_stamps_current_version(self):
        """[LOGIC] AC-3: 既定でも、v1 から読んだ Settings でも、書き出す版は常に現行版。"""
        assert Settings().to_dict() == {"schema_version": SCHEMA_VERSION}
        assert Settings.from_dict({}).to_dict()["schema_version"] == SCHEMA_VERSION

    def test_stamp_is_the_first_key(self):
        """[LOGIC] 版はファイルの先頭に出す（人が開いて最初に見るのが版であってほしい）。"""
        s = Settings.from_dict({"zzz_unknown": 1, "env": {"GOOGLE_MEET_STORAGE_STATE_PATH": "t"}})
        assert next(iter(s.to_dict())) == "schema_version"

    def test_file_round_trip_stamps_and_preserves_unknown_keys(self, tmp_path):
        """[LOGIC] AC-4: v1 のファイルを読んで書くと版が付き、未知キーは残る。"""
        path = tmp_path / "settings.json"
        path.write_text(json.dumps({"my_own_block": {"a": 1}}), encoding="utf-8")
        path.write_text(Settings.from_file(path).to_json(), encoding="utf-8")
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "schema_version": SCHEMA_VERSION,
            "my_own_block": {"a": 1},
        }

    def test_too_new_file_is_readable(self):
        """[LOGIC] AC-5: この doggies より新しい設定でも**読める**（例外を投げない）。

        読めなくすると、版が混ざった端末で ``doctor`` すら動かなくなり、原因を突き止める
        手段ごと失う。止めるのは書き込み側だけである（``project_settings.set_value``）。
        """
        s = Settings.from_dict({"schema_version": 99, "llm": {"backend": "codex"}, "future": 1})
        assert s.source_version == 99
        assert s.llm.backend == "codex"
        assert s.to_dict()["future"] == 1

    def test_legacy_key_under_current_stamp_is_an_anomaly(self):
        """[LOGIC] AC-8: stamp は現行版なのに旧 key が残る = 旧版が書き戻した痕跡。

        **黙って消さない。** 消すと「旧版がこのファイルを触った」証跡まで消え、
        「設定してあるのに効かない」の原因が誰にも辿れなくなる。
        """
        s = Settings.from_dict({"schema_version": SCHEMA_VERSION, "model": "small"})
        assert s.schema_anomalies == ["model"]
        assert s.to_dict()["model"] == "small"  # 値は保全される

    def test_migrated_file_has_no_anomaly(self):
        """[LOGIC] migration を通ったデータには矛盾が出ない（通った時点で消えている）。"""
        assert Settings.from_dict({"model": "small"}).schema_anomalies == []

    def test_version_metadata_is_excluded_from_equality(self):
        """[LOGIC] 由来メタデータは等価比較に入らない。

        ``merge`` / ``to_dict`` は ``self.whisper != WhisperConfig()`` のように**等価比較で
        「デフォルトか否か」を判定している**ので、由来を比較に含めると「v1 のファイルから
        読んだだけでデフォルト扱いされなくなる」形で判定が壊れる（``_extra`` と同じ罠）。
        """
        assert Settings.from_dict({}) == Settings()
        assert Settings.from_dict({"schema_version": SCHEMA_VERSION, "model": "x"}) == Settings(_extra={"model": "x"})

    def test_merge_keeps_the_most_advanced_version_and_all_anomalies(self):
        """[LOGIC] マージ後は最も進んだ版と全層の矛盾の和を持つ（層ごとの内訳は doctor が見る）。"""
        closer = Settings.from_dict({"schema_version": SCHEMA_VERSION, "model": "x"})
        farther = Settings.from_dict({"schema_version": 99})
        merged = closer.merge(farther)
        assert merged.source_version == 99
        assert merged.schema_anomalies == ["model"]


class TestPlugins:
    """``plugins.<name>``（#2442）: ``bind`` だけを所有し、他の子キーは保全。層をまたいで混ぜない。"""

    def test_bind_and_extra_round_trip(self):
        """[LOGIC] AC-6: ``repos`` など ``bind`` 以外のキーが書き戻し後も残る。"""
        raw = {
            "schema_version": SCHEMA_VERSION,
            "plugins": {"softwaredev": {"bind": ["~/.doggies/repos/github.com/org/a"], "repos": [{"x": 1}]}},
        }
        s = Settings.from_dict(raw)
        assert s.plugins["softwaredev"].bind == ["~/.doggies/repos/github.com/org/a"]
        assert s.plugins["softwaredev"].extra == {"repos": [{"x": 1}]}
        assert "plugins" not in s._extra  # noqa: SLF001
        assert s.to_dict()["plugins"] == raw["plugins"]

    def test_non_string_binds_are_dropped_and_empty_sections_vanish(self):
        s = Settings.from_dict({"plugins": {"x": {"bind": ["ok", 1, None]}, "y": {"bind": []}, "z": "oops"}})
        assert s.plugins["x"].bind == ["ok"] and s.plugins["y"].bind == [] and "z" not in s.plugins
        assert s.to_dict().get("plugins") == {"x": {"bind": ["ok"]}}

    def test_merge_does_not_mix_layers(self):
        """[LOGIC] AC-6: user 層の plugins は project 層へ混ざらない。"""
        project = Settings.from_dict({"plugins": {"a": {"bind": ["~/.doggies/repos/p"]}}})
        user = Settings.from_dict(
            {"plugins": {"a": {"bind": ["~/.doggies/repos/u"]}, "b": {"bind": ["~/.doggies/repos/b"]}}}
        )
        merged = project.merge(user)
        assert {k: v.bind for k, v in merged.plugins.items()} == {"a": ["~/.doggies/repos/p"]}
        empty = Settings().merge(user)
        assert empty.plugins == {}
