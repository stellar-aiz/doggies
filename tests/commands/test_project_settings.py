"""``commands/project_settings.py`` の unit test（#1233）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doggies.commands import project_settings as ps
from doggies.models.settings import SCHEMA_VERSION
from doggies.services import project_registry as pr
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _extra_field(path: tuple[str, ...], *, default_layer: str, secret: bool = False) -> ps._FieldSpec:
    def set_(settings, value: str) -> None:
        settings.set_extra_value(path, value)

    return ps._FieldSpec(
        get=lambda settings: str(settings.extra_value(path) or "") or None,
        set=set_,
        default_layer=default_layer,
        secret=secret,
    )


@pytest.fixture(autouse=True)
def _generic_fields(monkeypatch):
    """層の振り分け・secret の防御・伏せ字の仕組みを確かめるための欄（#2495 で内蔵の Slack の欄が消えた）。

    置き場は旧 Slack の欄と同じ位置を借りる（ファイルの中身の検査をそのまま使うため）。
    """
    monkeypatch.setitem(
        ps.FIELDS, "test_secret", _extra_field(("env", "SLACK_BOT_USER_OAUTH_TOKEN"), default_layer="org", secret=True)
    )
    monkeypatch.setitem(
        ps.FIELDS, "project.test_channel", _extra_field(("project", "slack", "channel", "id"), default_layer="project")
    )


def _make_project(base: Path, name: str) -> Path:
    proj = base / name
    (proj / "0_KeyContext").mkdir(parents=True)
    return proj


def _payload(capsys) -> dict:
    return json.loads(capsys.readouterr().out.strip())


class TestSetGetProjectLayer:
    def test_set_writes_project_layer_file(self, tmp_path, capsys):
        """AC-2: set は既定で project 層（<dir>/.doggies/settings.json）に書く。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "project.test_channel", "C123", json_output=True)
        assert code == 0
        settings_path = proj / ".doggies" / "settings.json"
        assert settings_path.exists()
        data = json.loads(settings_path.read_text())
        assert data["project"]["slack"]["channel"]["id"] == "C123"

    def test_set_writes_utf8_for_japanese_value(self, tmp_path, capsys):
        """AC-1/#1935: 日本語値は project 層ファイルへ UTF-8 で書かれる（locale 非依存）。

        以前は ``_save_layer`` の ``write_text()`` が encoding 未指定で、ja-JP Windows
        （cp932）ロケールでは cp932 バイトになっていた。
        """
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(
            proj,
            "myself.email",
            "山田@example.com",
            layer="project",
            json_output=True,
        )
        assert code == 0
        settings_path = proj / ".doggies" / "settings.json"
        raw = settings_path.read_bytes()
        data = json.loads(raw.decode("utf-8"))  # 厳密デコードできることが検証点。
        assert data["myself"]["email"] == "山田@example.com"

    def test_get_returns_value_from_effective_settings(self, tmp_path, capsys):
        """AC-3: get は実効値（3 層マージ後）を返す。"""
        proj = _make_project(tmp_path, "p")
        ps.run_set(proj, "project.test_channel", "C123", json_output=True)
        capsys.readouterr()
        code = ps.run_get(proj, "project.test_channel", json_output=True)
        assert code == 0
        assert _payload(capsys)["payload"]["value"] == "C123"

    def test_get_unset_key_returns_none(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        code = ps.run_get(proj, "project.test_channel", json_output=True)
        assert code == 0
        assert _payload(capsys)["payload"]["value"] is None

    def test_unknown_key_errors(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "nonexistent.key", "v", json_output=True)
        assert code == 1
        envelope = _payload(capsys)
        assert envelope["event"] == "error"
        assert "nonexistent.key" in envelope["payload"]["message"]


class TestListSettings:
    def test_list_returns_all_known_keys(self, tmp_path, capsys):
        """AC-4: list は現在の設定一覧を返す。"""
        proj = _make_project(tmp_path, "p")
        ps.run_set(proj, "project.test_channel", "C123", json_output=True)
        capsys.readouterr()
        code = ps.run_list(proj, json_output=True)
        assert code == 0
        settings = _payload(capsys)["payload"]["settings"]
        assert settings["project.test_channel"] == "C123"
        assert "test_secret" in settings  # 未設定でも key 自体は一覧に出る


class TestLayerSelector:
    """AC-5: --layer で org/user 層へ書き分けられる。"""

    def test_set_layer_user_writes_user_settings(self, tmp_path, capsys, _isolate_home):
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "test_secret", "user-key", layer="user", json_output=True)
        assert code == 0
        user_path = user_config_dir(_isolate_home) / "settings.json"
        data = json.loads(user_path.read_text())
        assert data["env"]["SLACK_BOT_USER_OAUTH_TOKEN"] == "user-key"
        # project 層は変更されない
        assert not (proj / ".doggies" / "settings.json").exists()

    def test_set_layer_org_requires_registered_org_id(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "test_secret", "org-key", layer="org", json_output=True)
        assert code == 1
        envelope = _payload(capsys)
        assert "org_id" in envelope["payload"]["message"] or "登録" in envelope["payload"]["message"]

    def test_set_layer_org_writes_org_storage_after_registration(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        pr.add_project(proj, org_id="acme")
        code = ps.run_set(proj, "test_secret", "org-key", layer="org", json_output=True)
        assert code == 0
        org_path = pr.org_storage_dir("acme") / "settings.json"
        data = json.loads(org_path.read_text())
        assert data["env"]["SLACK_BOT_USER_OAUTH_TOKEN"] == "org-key"

    def test_get_layer_explicit_does_not_merge(self, tmp_path, capsys):
        """--layer 指定時は 3 層マージせず、その層のファイルだけを読む。"""
        proj = _make_project(tmp_path, "p")
        ps.run_set(proj, "test_secret", "user-key", layer="user", json_output=True)
        capsys.readouterr()
        code = ps.run_get(proj, "test_secret", layer="project", json_output=True)
        assert code == 0
        assert _payload(capsys)["payload"]["value"] is None  # project 層には無い


class TestProjectTypeValidation:
    """AC-6: project.type の set は無効値を拒否する。"""

    def test_valid_value_accepted(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "project.type", "strategy", json_output=True)
        assert code == 0

    def test_invalid_value_rejected_with_valid_list(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "project.type", "not-a-real-type", json_output=True)
        assert code == 1
        message = _payload(capsys)["payload"]["message"]
        assert "strategy" in message  # 有効な値一覧が含まれる

    def test_invalid_value_does_not_write_file(self, tmp_path):
        proj = _make_project(tmp_path, "p")
        ps.run_set(proj, "project.type", "bogus", json_output=True)
        assert not (proj / ".doggies" / "settings.json").exists()


class TestDefaultLayerRouting:
    """AC-1/AC-2: `--layer` 省略時に key の自然な層（default_layer）へ自動ルーティングする（#1318）。"""

    def test_org_default_secret_routes_to_org_when_bound(self, tmp_path, capsys, _isolate_home):
        """AC-1: org 紐付け済みで `--layer` 省略の test_secret は org 層へ書かれる。"""
        proj = _make_project(tmp_path, "p")
        pr.add_project(proj, org_id="acme")

        code = ps.run_set(proj, "test_secret", "xoxb-fake-token", json_output=True)
        assert code == 0

        org_path = pr.org_storage_dir("acme") / "settings.json"
        assert org_path.exists()
        assert ps.get_value(proj, "test_secret", layer="org") == "xoxb-fake-token"
        assert ps.get_value(proj, "test_secret", layer="project") is None  # project 層には書かない
        payload = _payload(capsys)["payload"]
        assert payload["layer"] == "org"  # 実際に書いた層を返す

    def test_project_key_routes_to_project(self, tmp_path, capsys):
        """AC-2: project.* key の省略時挙動は従来どおり project 層（挙動不変）。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "project.type", "strategy", json_output=True)
        assert code == 0
        assert ps.get_value(proj, "project.type", layer="project") == "strategy"
        assert _payload(capsys)["payload"]["layer"] == "project"


class TestSecretGuards:
    """AC-3/AC-4: secret の project 層書き込みガードと org 未紐付けエラー導線（#1318）。"""

    def test_secret_to_project_without_force_errors(self, tmp_path, capsys):
        """AC-3: secret + `--layer project` は `--force` なしでエラー（どこにも書かない）。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "test_secret", "xoxb-fake", layer="project", json_output=True)
        assert code == 1
        message = _payload(capsys)["payload"]["message"]
        assert "--force" in message
        assert not (proj / ".doggies" / "settings.json").exists()

    def test_secret_to_project_with_force_writes(self, tmp_path, capsys):
        """AC-3: secret + `--layer project --force` は project 層へ書ける。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "test_secret", "xoxb-fake", layer="project", force=True, json_output=True)
        assert code == 0
        assert ps.get_value(proj, "test_secret", layer="project") == "xoxb-fake"
        assert _payload(capsys)["payload"]["layer"] == "project"

    def test_org_default_secret_unbound_errors_and_writes_nothing(self, tmp_path, capsys, _isolate_home):
        """AC-4: org 未紐付け + org 既定 secret（`--layer` 省略）はエラーで案内し、どの層にも書かない。"""
        proj = _make_project(tmp_path, "p")  # org 紐付けなし

        code = ps.run_set(proj, "test_secret", "xoxb-fake", json_output=True)
        assert code == 1
        message = _payload(capsys)["payload"]["message"]
        assert "doggies project import ." in message  # 登録へ導く（登録済みなら既定の所属に書く・#3147）
        assert "--layer user" in message  # user 層の明示も案内
        # どの層にも書かれない（user 層へ黙ってフォールバックしない）
        assert not (proj / ".doggies" / "settings.json").exists()
        assert not (user_config_dir(_isolate_home) / "settings.json").exists()

    def test_non_secret_key_to_project_needs_no_force(self, tmp_path, capsys):
        """非 secret（project.test_channel）は `--layer project` でも `--force` 不要。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "project.test_channel", "C123", layer="project", json_output=True)
        assert code == 0


class TestSecretMasking:
    """secret key の set/list 出力マスク（#1326）。get は明示的な値要求なので対象外。"""

    def test_set_masks_secret_value_in_json_payload(self, tmp_path, capsys):
        """AC-1: secret key の set --json 出力は value をマスクする（平文が残らない）。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "test_secret", "xoxb-fake-1234-abcd5678", layer="project", force=True, json_output=True)
        assert code == 0
        payload = _payload(capsys)["payload"]
        assert payload["value"] != "xoxb-fake-1234-abcd5678"
        assert payload["value"].endswith("5678")
        assert "xoxb-fake-1234-abcd5678" not in json.dumps(payload)

    def test_set_masks_secret_value_in_text_output(self, tmp_path, capsys):
        """AC-1: secret key の set text 出力も value をマスクする。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(
            proj, "test_secret", "xoxb-fake-1234-abcd5678", layer="project", force=True, json_output=False
        )
        assert code == 0
        out = capsys.readouterr().out
        assert "xoxb-fake-1234-abcd5678" not in out
        assert "5678" in out

    def test_set_masks_short_secret_value_entirely(self, tmp_path, capsys):
        """4 文字以下の secret は末尾も見せず全体をマスクする（長さの手掛かりも与えない）。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "test_secret", "ab", layer="project", force=True, json_output=True)
        assert code == 0
        payload = _payload(capsys)["payload"]
        assert payload["value"] == "****"

    def test_set_non_secret_value_is_not_masked(self, tmp_path, capsys):
        """AC-3: 非 secret key（project.test_channel）の出力は不変。"""
        proj = _make_project(tmp_path, "p")
        code = ps.run_set(proj, "project.test_channel", "C1234567890", json_output=True)
        assert code == 0
        assert _payload(capsys)["payload"]["value"] == "C1234567890"

    def test_list_masks_secret_value(self, tmp_path, capsys):
        """list も secret key をマスクする（実装時判断。set と同じ出口を通るため対象に含める）。"""
        proj = _make_project(tmp_path, "p")
        ps.run_set(proj, "test_secret", "xoxb-fake-1234-abcd5678", layer="project", force=True, json_output=True)
        capsys.readouterr()
        code = ps.run_list(proj, layer="project", json_output=True)
        assert code == 0
        settings = _payload(capsys)["payload"]["settings"]
        assert settings["test_secret"] != "xoxb-fake-1234-abcd5678"
        assert settings["test_secret"].endswith("5678")

    def test_list_non_secret_value_is_not_masked(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "p")
        ps.run_set(proj, "project.test_channel", "C1234567890", json_output=True)
        capsys.readouterr()
        code = ps.run_list(proj, json_output=True)
        assert code == 0
        settings = _payload(capsys)["payload"]["settings"]
        assert settings["project.test_channel"] == "C1234567890"


class TestGetValue:
    """``get_value``（emit を伴わない合成用 get、#1299 で ``set_value`` のミラーとして新設）。"""

    def test_get_value_roundtrips_set_value(self, tmp_path):
        proj = _make_project(tmp_path, "p")
        ps.set_value(proj, "project.test_channel", "C123")
        assert ps.get_value(proj, "project.test_channel") == "C123"

    def test_get_value_missing_file_is_unset(self, tmp_path):
        proj = _make_project(tmp_path, "p")  # .doggies/settings.json を作らない
        assert ps.get_value(proj, "project.type") is None

    def test_get_value_unknown_key_raises(self, tmp_path):
        proj = _make_project(tmp_path, "p")
        with pytest.raises(ps.SettingsKeyError):
            ps.get_value(proj, "no.such.key")


class TestSchemaVersionOnWrite:
    """書き込み側の版の扱い（#2097 / 設計は #2064）。

    読み取りは best-effort で続けるが、**書き込みだけは新しすぎる設定を拒否する**。
    ``to_dict`` は自分が知っている形しか書けないので、新しい版のファイルを古い doggies が
    保存すると stamp だけ落ちて「v2 なのに v3 の中身」という最悪の状態が残るためである。
    """

    def _user_settings(self, home: Path) -> Path:
        return user_config_dir(home) / "settings.json"

    def test_too_new_layer_is_refused_and_left_untouched(self, tmp_path, capsys, _isolate_home):
        """[LOGIC] AC-6: この doggies より新しい層は exit 1 で拒否し、1 バイトも書かない。"""
        proj = _make_project(tmp_path, "p")
        path = self._user_settings(_isolate_home)
        path.parent.mkdir(parents=True)
        original = json.dumps({"schema_version": 99, "llm": {"backend": "claude"}})
        path.write_text(original, encoding="utf-8")

        code = ps.run_set(proj, "llm.backend", "codex", layer="user", json_output=True)

        assert code == 1
        assert "doggies を更新してください" in _payload(capsys)["payload"]["message"]
        assert path.read_text(encoding="utf-8") == original  # 書き換えていない

    def test_saving_a_v1_file_records_the_migration(self, tmp_path, capsys, _isolate_home):
        """[LOGIC] AC-7: v1 のファイルを保存すると版が上がり、その一度きりの事実が payload に残る。

        書き込み経路は 1 本なので、ここに載せれば「いつ誰のファイルが新形式へ上がったか」が
        全部残る。保存後に読むと必ず現行版なので、**保存前**に観測しないと記録できない。
        """
        proj = _make_project(tmp_path, "p")
        path = self._user_settings(_isolate_home)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"myself": {"email": "a@example.com"}}), encoding="utf-8")

        code = ps.run_set(proj, "llm.backend", "codex", layer="user", json_output=True)

        assert code == 0
        payload = _payload(capsys)["payload"]
        assert payload["schema_version"] == SCHEMA_VERSION
        assert payload["migrated_from"] == 1
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["schema_version"] == SCHEMA_VERSION
        assert data["myself"]["email"] == "a@example.com"  # 既存の値は保つ

    def test_saving_a_current_file_records_no_migration(self, tmp_path, capsys, _isolate_home):
        """[LOGIC] AC-7 の対照: 既に現行版なら ``migrated_from`` は null。"""
        proj = _make_project(tmp_path, "p")
        path = self._user_settings(_isolate_home)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"schema_version": SCHEMA_VERSION}), encoding="utf-8")

        assert ps.run_set(proj, "llm.backend", "codex", layer="user", json_output=True) == 0
        assert _payload(capsys)["payload"]["migrated_from"] is None

    def test_new_file_records_no_migration(self, tmp_path, capsys, _isolate_home):
        """[LOGIC] まだ無いファイルは「上がった」わけではないので ``migrated_from`` は null。"""
        proj = _make_project(tmp_path, "p")
        assert ps.run_set(proj, "project.type", "strategy", json_output=True) == 0
        assert _payload(capsys)["payload"]["migrated_from"] is None

    def test_unresolvable_org_layer_still_reports_the_guard_message(self, tmp_path, capsys, _isolate_home):
        """[LOGIC] 版の先読みがガードのエラーを横取りしない（回帰よけ）。

        観測のための先読みが層の解決に失敗したとき、利用者に届くべきなのは org 紐付けへ導く
        Guard 2 の案内であって、汎用のパス解決エラーではない。
        """
        proj = _make_project(tmp_path, "p")  # org 紐付けなし
        assert ps.run_set(proj, "test_secret", "xoxb-fake", json_output=True) == 1
        assert "doggies project import ." in _payload(capsys)["payload"]["message"]


class TestWhisperModel:
    """#2993: 日本語の文字起こしのモデルを ``whisper.model`` で選ぶ。"""

    def _user(self, home: Path) -> Path:
        return user_config_dir(home) / "settings.json"

    def test_set_writes_ja_in_user_layer_and_keeps_other_languages(self, tmp_path, capsys, _isolate_home):
        """#2993-AC-1: ``ja`` だけを書き換え、他の言語の指定は残す。 # [LOGIC]"""
        path = self._user(_isolate_home)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"whisper": {"model": {"en": "large-v3-turbo"}}}), encoding="utf-8")
        proj = _make_project(tmp_path, "p")
        assert ps.run_set(proj, "whisper.model", "medium-q5_0", json_output=True) == 0
        saved = _payload(capsys)["payload"]
        assert saved["layer"] == "user" and saved["value"] == "medium-q5_0"
        assert json.loads(path.read_text())["whisper"]["model"] == {"en": "large-v3-turbo", "ja": "medium-q5_0"}
        assert not (proj / ".doggies" / "settings.json").exists()
        assert ps.run_get(proj, "whisper.model", json_output=True) == 0
        assert _payload(capsys)["payload"]["value"] == "medium-q5_0"

    def test_get_unset_returns_language_default(self, tmp_path, capsys):
        """未指定なら標準（kotoba-v2）を返す（desktop が今の選択を表示できる）。 # [LOGIC]"""
        assert ps.run_get(_make_project(tmp_path, "p"), "whisper.model", json_output=True) == 0
        assert _payload(capsys)["payload"]["value"] == "kotoba-v2"

    def test_unknown_model_is_refused_with_valid_list(self, tmp_path, capsys, _isolate_home):
        """#2993-AC-1: カタログに無い値は理由つきで拒み、書かない。 # [LOGIC]"""
        assert ps.run_set(_make_project(tmp_path, "p"), "whisper.model", "tiny", json_output=True) == 1
        message = _payload(capsys)["payload"]["message"]
        assert "tiny" in message and "medium-q5_0" in message
        assert not self._user(_isolate_home).exists()

    def test_project_layer_is_refused(self, tmp_path, capsys):
        """文字起こしは user 層だけを読むので、他の層には置かせない。 # [LOGIC]"""
        assert ps.run_set(_make_project(tmp_path, "p"), "whisper.model", "medium-q5_0", layer="project") == 1

    @pytest.mark.parametrize("speech", [True, False])
    def test_get_reports_the_recognizer_in_use(self, tmp_path, capsys, monkeypatch, write_ggml_model, speech):
        """#3172 AC-5: 会議の言語ごとに、いま使われる手段とモデルの名前を ``in_use`` で返す（desktop が表示する）。

        # [LOGIC]
        """
        from doggies.services import speech_analyzer, onnx_speech

        monkeypatch.setattr(speech_analyzer, "is_available", lambda: speech)
        monkeypatch.setattr(onnx_speech, "installed", lambda: True)
        from doggies.models import transcription

        monkeypatch.setattr(transcription, "model_state", lambda *args: transcription.ModelState.READY)
        assert ps.run_get(_make_project(tmp_path, "p"), "whisper.model", json_output=True) == 0
        payload = _payload(capsys)["payload"]
        assert "in_effect" not in payload
        assert payload["in_use"] == [
            {"language": "ja", "recognizer": "onnxruntime:haas-ja-v1.5-int8", "model_name": "Haas-ja v1.5 INT8"},
            {
                "language": "en",
                "recognizer": "onnxruntime:parakeet-tdt-0.6b-v2-int8",
                "model_name": "Parakeet TDT 0.6B v2 INT8",
            },
        ]
        if not speech:
            # desktop の読み取りのテストが入力にしている本物の出力と、同じ payload を出し続ける（形がずれたら落ちる）。
            fixture = Path(__file__).resolve().parents[2] / "desktop/src/lib/user-settings.in-use.fixture.json"
            assert payload == json.loads(fixture.read_text(encoding="utf-8"))["payload"]


def test_user_only_keys_read_the_user_layer_even_if_project_has_whisper(tmp_path, capsys, _isolate_home):
    """#2993: 文字起こしは user 層だけを読むので、get / list も project 層の ``whisper`` に隠されない。 # [LOGIC]"""
    proj = _make_project(tmp_path, "p")
    (proj / ".doggies").mkdir()
    (proj / ".doggies" / "settings.json").write_text(
        json.dumps({"schema_version": SCHEMA_VERSION, "whisper": {"system_audio": False}}), encoding="utf-8"
    )
    assert ps.run_set(proj, "whisper.model", "medium-q5_0", json_output=True) == 0
    capsys.readouterr()
    assert ps.run_get(proj, "whisper.model", json_output=True) == 0
    assert _payload(capsys)["payload"]["value"] == "medium-q5_0"
    assert ps.run_list(proj, json_output=True) == 0
    listed = _payload(capsys)["payload"]["settings"]
    assert listed["whisper.model"] == "medium-q5_0"


def test_removed_live_transcription_setting_is_unknown(tmp_path, capsys, _isolate_home):
    """#3185 AC-2: 会議中の文字起こしの設定は無い。古い値が残っていても読むだけでは書き換えない。 # [LOGIC]"""
    proj = _make_project(tmp_path, "p")
    user_path = user_config_dir(_isolate_home) / "settings.json"
    user_path.parent.mkdir(parents=True)
    stale = json.dumps(
        {"schema_version": SCHEMA_VERSION, "whisper": {"system_audio": True, "realtime_transcription": True}}
    )
    user_path.write_text(stale, encoding="utf-8")

    assert ps.run_get(proj, "whisper.realtime_transcription", json_output=True) == 1
    assert "未知の key" in capsys.readouterr().out
    assert ps.run_set(proj, "whisper.realtime_transcription", "true", json_output=True) == 1
    capsys.readouterr()
    assert ps.run_list(proj, json_output=True) == 0
    assert "whisper.realtime_transcription" not in _payload(capsys)["payload"]["settings"]
    assert user_path.read_bytes() == stale.encode("utf-8")
