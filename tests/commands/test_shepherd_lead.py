"""shepherd lead の CLI 実行・sidecar 生成・Slack Card を検証する。"""

from __future__ import annotations

import dataclasses
import json

import pytest

from doggies.commands.shepherd import lead as L
from doggies.commands.shepherd.lead import _lead_card
from doggies.domain.shepherd.lead import LeadData, LeadResult


def _data() -> LeadData:
    return LeadData(
        client="○○株式会社",
        last_client_meeting="1_Communication/Minutes/20260601_client.md",
        internal_meetings=["1_Communication/Minutes/20260605_社内PS.md"],
        previous_discussion=["KPI 設計を議論した", "宿題をいただいた"],
        next_topics=["ロードマップを共有したい", "優先度を決定したい"],
    )


_VALID_LEAD_JSON = json.dumps(
    {
        "client": "○○株式会社",
        "last_client_meeting": "1_Communication/Minutes/20260601_client.md",
        "internal_meetings": ["1_Communication/Minutes/20260605_社内PS.md"],
        "previous_discussion": ["KPI 設計を議論した", "宿題をいただいた"],
        "next_topics": ["ロードマップを共有したい", "優先度を決定したい"],
    },
    ensure_ascii=False,
)


def _seed_sidecar(tmp_path) -> None:
    """host 経路テスト用に「コンテナが書いたもの」として決定論 sidecar lead.json を seed する。"""
    path = L._lead_sidecar_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dataclasses.asdict(_data()), ensure_ascii=False), encoding="utf-8")


def _stub_session(monkeypatch, result_text: str, *, session_id: str = "s1") -> None:
    """``run_lead_session`` を stub し LLM / skill install を回避する（決定論フローのみ検証）。"""

    async def _fake_session(_gateway, *, last_client_meeting=None):
        return LeadResult(session_id=session_id, result=result_text)

    monkeypatch.setattr(L, "run_lead_session", _fake_session, raising=True)
    monkeypatch.setattr(L, "install_user_skills", lambda *a, **k: None, raising=True)
    monkeypatch.setattr(L, "sweep_project_skills", lambda *a, **k: None, raising=True)


class TestLeadSidecar:
    def test_writes_lead_json_sidecar_on_success(self, tmp_path, monkeypatch):
        """検証成功時、LEADER.md と並んで決定論 sidecar 1_Communication/lead.json を書く。"""
        _stub_session(monkeypatch, _VALID_LEAD_JSON)

        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        L.run_lead(str(tmp_path))

        sidecar = tmp_path / "1_Communication" / "lead.json"
        assert sidecar.is_file()
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        assert data["client"] == "○○株式会社"
        assert data["previous_discussion"] == ["KPI 設計を議論した", "宿題をいただいた"]
        # sidecar は LeadData へ読み戻せる
        loaded = L._read_lead_sidecar(tmp_path)
        assert loaded == _data()

    def test_no_sidecar_on_soft_fail(self, tmp_path, monkeypatch):
        """検証失敗（soft-fail）時は sidecar を書かない（生テキストは LEADER.md に退避）。"""
        _stub_session(monkeypatch, "これは JSON ではありません")

        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        L.run_lead(str(tmp_path))

        assert not (tmp_path / "1_Communication" / "lead.json").exists()
        assert L._read_lead_sidecar(tmp_path) is None
        assert (tmp_path / "1_Communication" / "LEADER.md").read_text(encoding="utf-8") == "これは JSON ではありません"


class TestRunLeadHostContainerSplit:
    def test_host_delegates_to_container_and_posts_from_sidecar(self, tmp_path, monkeypatch):
        """host（DOGGIES_IN_CONTAINER なし）は run_in_container へ委譲し、exit(0) 後に sidecar を読んで egress。"""
        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        _seed_sidecar(tmp_path)

        calls: dict = {}

        def _fake_run_in_container(argv, *, project_dir, backend_name, hydrate_globs, image=None):
            calls["argv"] = argv
            calls["hydrate_globs"] = hydrate_globs
            calls["backend_name"] = backend_name
            return 0

        posted: list = []
        monkeypatch.setattr(L.confinement, "run_confined", _fake_run_in_container)
        monkeypatch.setattr(L, "_post_notification", lambda settings, data: posted.append(data) or True)

        L.run_lead(str(tmp_path), backend_name="claude")

        # container へ /work（位置引数）+ --quiet で委譲し、egress 用 hydrate glob を渡す
        assert calls["argv"][:4] == ["shepherd", "lead", "/work", "--quiet"]
        assert "--dir" not in calls["argv"]  # DIR は位置引数（--dir は shepherd join 専用）
        assert "--backend" in calls["argv"] and "claude" in calls["argv"]
        assert calls["hydrate_globs"] == ("0_KeyContext/**/*.md", "1_Communication/Minutes/**/*.md")
        # host が sidecar から egress（コンテナは post しない）
        assert len(posted) == 1
        assert posted[0].client == "○○株式会社"

    def test_host_installs_skills_before_spawning_confined_child(self, tmp_path, monkeypatch):
        """[LOGIC] host は confined 子を spawn する前に install する（#1565 意思決定 3）。

        lead の install は ``_run_lead_compute``（confined 子の中でしか走らない）にあり、そこでは
        guard により no-op になる。host 側で通さないと lead は skills を一度も install しない。
        """
        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        _seed_sidecar(tmp_path)
        order: list[str] = []
        monkeypatch.setattr(L, "install_user_skills", lambda *a, **k: order.append("install"))
        monkeypatch.setattr(L.confinement, "run_confined", lambda *a, **k: (order.append("run_confined"), 0)[1])
        monkeypatch.setattr(L, "_post_notification", lambda *a, **k: True)

        L.run_lead(str(tmp_path), backend_name="claude")

        assert order == ["install", "run_confined"]

    def test_host_quiet_skips_post(self, tmp_path, monkeypatch):
        """--quiet なら host はコンテナ後の Slack 投稿をスキップする。"""
        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        _seed_sidecar(tmp_path)
        posted: list = []
        monkeypatch.setattr(L.confinement, "run_confined", lambda *a, **k: 0)
        monkeypatch.setattr(L, "_post_notification", lambda *a, **k: posted.append(1) or True)

        L.run_lead(str(tmp_path), backend_name="claude", quiet=True)
        assert posted == []

    def test_in_container_runs_in_process_not_docker(self, tmp_path, monkeypatch):
        """コンテナ内（DOGGIES_IN_CONTAINER=1）は run_in_container を呼ばず in-process で artifact を書く。"""
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        _stub_session(monkeypatch, _VALID_LEAD_JSON)
        called: list = []
        monkeypatch.setattr(L.confinement, "run_confined", lambda *a, **k: called.append(1) or 0)

        L.run_lead(str(tmp_path), backend_name="claude", quiet=True)

        assert called == []  # docker は呼ばれない
        # in-process パスが LEADER.md + sidecar を書く
        assert (tmp_path / "1_Communication" / "LEADER.md").is_file()
        assert (tmp_path / "1_Communication" / "lead.json").is_file()


class TestLeadCard:
    def test_card_has_header_with_client(self):
        card = _lead_card(_data())
        header = card.blocks[0]
        assert header.kind == "header"
        assert "○○株式会社" in header.text

    def test_card_has_two_labeled_bullet_sections(self):
        card = _lead_card(_data())
        kinds = [(b.kind, b.label) for b in card.blocks]
        assert ("section", "前回打ち合わせの内容") in kinds
        assert ("section", "今回打ち合わせで議論したいこと") in kinds
        bullets = [b for b in card.blocks if b.kind == "bullets"]
        assert bullets[0].items == ("KPI 設計を議論した", "宿題をいただいた")
        assert bullets[1].items == ("ロードマップを共有したい", "優先度を決定したい")

    def test_fallback_is_plain_text_with_client(self):
        card = _lead_card(_data())
        assert "○○株式会社" in card.fallback
        # fallback は Block Kit ではなく通知用 plain text。
        assert card.fallback


class TestContainerLeadArgv:
    """#913 S1a: コンテナ内 ``shepherd lead`` の argv が実 CLI と整合すること。

    unit が ``runner.run_in_container`` を mock したため in-container CLI のオプション整合
    （``DIR`` は ``--dir`` でなく位置引数）を検証できず、e2e で初めて "No such option: --dir"
    を検出した。生成 argv を実 click CLI に通し、当該バグ class を回帰固定する。
    """

    def test_argv_uses_positional_dir_not_option(self):
        argv = L._container_lead_argv(backend_name="claude", last_rel=None)
        assert argv[:3] == ["shepherd", "lead", "/work"]  # DIR は位置引数
        assert "--dir" not in argv
        assert "--quiet" in argv and "claude" in argv

    def test_argv_includes_last_client_minutes_when_given(self):
        argv = L._container_lead_argv(backend_name="codex", last_rel="1_Communication/Minutes/x.md")
        assert "--last-client-meeting-minutes" in argv
        assert "/work/1_Communication/Minutes/x.md" in argv
        assert "codex" in argv

    def test_generated_argv_parses_against_real_cli(self, monkeypatch):
        from click.testing import CliRunner

        from doggies.cli import cli

        # run_lead 本体は走らせず、click の parse 整合だけを検証する。
        monkeypatch.setattr(L, "run_lead", lambda *a, **k: None)
        argv = L._container_lead_argv(backend_name="claude", last_rel=None)
        ok = CliRunner().invoke(cli, argv)
        assert ok.exit_code == 0, ok.output
        # 旧バグ形（--dir）は実 CLI で parse error になること（回帰ガード）。
        bad = CliRunner().invoke(cli, ["shepherd", "lead", "--dir", "/work", "--quiet", "--backend", "claude"])
        assert bad.exit_code != 0


class TestConfinedOutputOwnership:
    """#1359: ユーザー向け表示は host が一元所有し、confined 子はバナーを出さない。

    子の stdout/stderr は親端末へ継承されるため、子が成功バナーを出すと host のバナーと
    二重に見える（seatbelt が ``/work`` を実パスへ読み替えるため区別も付かない）。
    """

    def test_in_container_success_emits_no_user_banner(self, tmp_path, monkeypatch, capsys):
        """[LOGIC] AC-1: confined 子は成功時にユーザー向け出力を一切出さない（artifact は書く）。"""
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        _stub_session(monkeypatch, _VALID_LEAD_JSON)

        L.run_lead(str(tmp_path), backend_name="claude", quiet=True)

        assert capsys.readouterr().out == ""
        # artifact + sidecar は従来どおり書かれる
        assert (tmp_path / "1_Communication" / "LEADER.md").is_file()
        assert (tmp_path / "1_Communication" / "lead.json").is_file()

    def test_in_container_soft_fail_emits_no_warning_banner(self, tmp_path, monkeypatch, capsys):
        """[LOGIC] AC-1 系: soft-fail 時も子は無表示で退避のみ（表示は host が sidecar 欠如から出す）。"""
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        _stub_session(monkeypatch, "これは JSON ではありません")

        L.run_lead(str(tmp_path), backend_name="claude", quiet=True)

        assert capsys.readouterr().out == ""
        assert (tmp_path / "1_Communication" / "LEADER.md").read_text(encoding="utf-8") == "これは JSON ではありません"
        assert not (tmp_path / "1_Communication" / "lead.json").exists()

    def test_host_success_prints_single_neutral_banner(self, tmp_path, monkeypatch, capsys):
        """[LOGIC] AC-2: host 経路成功時、完了バナーは 1 回だけ・「（container）」表記なし。"""
        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        _seed_sidecar(tmp_path)
        monkeypatch.setattr(L.confinement, "run_confined", lambda *a, **k: 0)
        monkeypatch.setattr(L, "_post_notification", lambda *a, **k: True)

        L.run_lead(str(tmp_path), backend_name="claude")

        out = capsys.readouterr().out
        assert out.count("shepherd lead 完了") == 1
        assert "（container）" not in out
        assert "通知先に投稿しました" in out

    def test_host_failure_keeps_error_and_nonzero_exit(self, tmp_path, monkeypatch, capsys):
        """[LOGIC] AC-3: 子の非ゼロ exit は従来どおりエラー表示 + 同 exit code（#1332 回帰防止）。"""
        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        monkeypatch.setattr(L.confinement, "run_confined", lambda *a, **k: 3)

        with pytest.raises(SystemExit) as ei:
            L.run_lead(str(tmp_path), backend_name="claude")

        assert ei.value.code == 3
        out = capsys.readouterr().out
        assert "失敗しました" in out and "doctor" in out


def test_post_notification_uses_configured_destination_and_identity(monkeypatch, tmp_path):
    """現行 CLI の投稿経路を connector の起動まで実行し、宛先の設定・カード・犬の名前を確認する（#2495）。"""
    from tests.services import fake_connector
    from tests.services.fake_connector import setting

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: False)
    fake_connector.install(
        home / ".doggies" / "connectors",
        "chat",
        {"channel": setting("project"), "record": setting("project", required=False)},
    )
    record = tmp_path / "record.jsonl"
    (tmp_path / ".doggies").mkdir()
    (tmp_path / ".doggies" / "settings.json").write_text(
        json.dumps({"project": {"connectors": {"chat": {"channel": "C_LEAD", "record": str(record)}}}}),
        encoding="utf-8",
    )
    assert L._post_notification(tmp_path, _data()) is True
    (call,) = [json.loads(line)["request"] for line in record.read_text().splitlines()]
    assert call["operation"] == "post_card"
    assert call["settings"]["channel"] == "C_LEAD"
    assert call["context"] == {"dog": "shepherd"}
    card = call["args"]["card"]
    assert "○○株式会社" in card["fallback"]
    assert card["blocks"][0]["kind"] == "header"
