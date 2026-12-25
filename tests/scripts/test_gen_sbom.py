"""``scripts/gen_sbom.py`` の契約（#2052）。

**この test が守るのは「SBOM が嘘をつかないこと」だけ**である。component の件数や
個々の版は lockfile が動けば変わるので固定しない。固定するのは次の 4 つ:

1. **pin を正本から読めている**（ハードコードしていない）。手で書いた在庫表は腐る
   という #2061 の学びを、SBOM 自身が踏まないための回帰ガード
2. **読めなかったものを黙って省略しない**（``unresolved`` に出る）。「載っていない」と
   「読めなかった」を区別できないと監査の器として失格になる
3. **出荷されないものを出荷されると言わない**（scope の区別）
4. **license を読めていない ``required`` component を検査の外に置かない**（#2128）。
   ここが fail-open だと、守りたいもの（気づかずに入る copyleft）がちょうど検査から
   漏れる。免除は ``LICENSE_EXEMPT_ECOSYSTEMS`` / ``PENDING_LICENSE_GAPS`` に理由つきで
   名前を書く形しか認めない
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module():
    """``scripts/`` は package ではないので spec から直接ロードする。

    ``gen_sbom`` は doggies を import しない（CI が依存ツリーを払わずに走れるようにする
    ため。``official_skill_canary`` と同じ理由）。その性質をこの読み込み方自体が示す。
    """
    path = REPO_ROOT / "scripts" / "gen_sbom.py"
    spec = importlib.util.spec_from_file_location("gen_sbom", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gen_sbom():
    return _load_module()


@pytest.fixture(scope="module")
def sbom(gen_sbom):
    return gen_sbom.build_sbom(build_kind="slim")


def _sbom_identity(bom: dict) -> dict:
    """SBOM のうち**実行ごとに動かないはずの全部**（時刻だけ除く）。

    「ホストを見ていない」は、値を 1 つずつ数え上げるのではなく**丸ごと一致する**ことで
    しか言い切れない。除外を増やすときは 1 か所で増やす。
    """
    return {
        "serialNumber": bom["serialNumber"],
        "metadata": {k: v for k, v in bom["metadata"].items() if k != "timestamp"},
        "components": bom["components"],
    }


def _prop(obj: dict, name: str) -> str | None:
    return next((p["value"] for p in obj.get("properties", []) if p["name"] == name), None)


def _by_eco(sbom: dict, eco: str) -> list[dict]:
    return [c for c in sbom["components"] if _prop(c, "doggies:ecosystem") == eco]


#: **いま license を読めていないが、解消を別 Issue が持つ** component（#2128）。
#:
#: fail-closed の抜け道ではなく**引き継ぎの台帳**である。ここに無い新しい穴は落ちるし、
#: ここに在る項目が解消されたら「台帳から消せ」と落ちる（``TestLicenseGateIsFailClosed``）。
#: **つまりこの表は縮むしかない。** 増える方向に動いたら人がレビューで気づく。
#: **いまは空である**（#2129 で PortableGit / node / ggml:kotoba-v2 を解消した）。器を残して
#: あるのは、次に穴が開いたときの置き場をゲートと一緒に示すため。
PENDING_LICENSE_GAPS: dict[str, str] = {}


#: **同梱している GPL 系の義務を「認知済み」として名指しする台帳**（#2129 の意思決定 3）。
#:
#: ゲートの意図は「GPL を使ってはならない」ではなく**気づかずに入ることを防ぐ**ことなので、
#: 負うと決めたものは理由と所有 Issue つきでここに書く。``PENDING_LICENSE_GAPS`` と同じく
#: **縮むしかない** —— 台帳に無い GPL は落ちるし、台帳に在るのに GPL でなくなった名前も
#: 「消せ」と落ちる。
#:
#: 中身は PortableGit 同梱の MSYS2 ユーザーランド（#1275）である。**Claude Code が Windows で
#: bash を要求する限り strong copyleft は 0 にならない** —— bash も coreutils も
#: GPL-3.0-or-later だから。同梱範囲は #2161 で Bash tool の閉包（17 パッケージ）へ絞り、
#: **認知台帳**は 58 件から 15 件（MSYS2 パッケージ 14 件 ＋ 親の PortableGit）へ縮んだ。
_MSYS2_OBLIGATION = (
    "PortableGit（Windows sidecar の git-bash）同梱の MSYS2 ユーザーランド。Bash tool の実行基盤で、"
    "Claude Code が bash を要求する限り外せない（#1275 / #2129）。同梱範囲は Bash tool の閉包へ絞り済み"
    "（#2161）。告知・license 本文の同梱・ソース提供の申出は #2096"
)

#: ``PortableGit`` 親そのものが 1 行目に居るのは、親の ``licenses`` が子の SPDX の AND 式だから
#: である（``_portable_git_bundle``）。閉包へ絞る前は perl の二重 license（``Artistic-1.0-Perl OR
#: GPL-1.0-or-later``）が式に ``OR`` を持ち込み、**選択式とみなされてゲートを素通りしていた**。
#: 絞った結果 ``OR`` が消えて、親も義務を負う側に正しく現れた（#2161）。いまは判定が式の構造を
#: 見るので、**子が選択式を持ち込んでも親は素通りしない**（#2186）—— 親の出現は同梱範囲に
#: 依らない。
ACKNOWLEDGED_GPL_OBLIGATIONS: dict[str, str] = dict.fromkeys(
    (
        "PortableGit",
        "bash",
        "coreutils",
        "findutils",
        "gawk",
        "gcc-libs",
        "gmp",
        "grep",
        "libiconv",
        "libintl",
        "libreadline",
        "mpfr",
        "msys2-runtime",
        "sed",
        "which",
    ),
    _MSYS2_OBLIGATION,
)


def _forced_gpl(gen_sbom, sbom: dict) -> list[str]:
    """**選択の余地なく GPL 系を負う** ``required`` component の名前。

    ``MIT OR Apache-2.0 OR LGPL-2.1-or-later`` のような選択式は他を選べるので対象外。
    走査は ``gen_sbom.forced_copyleft`` を共有する（検査側に別の走査を書かない）。
    **ソース提供（#2096 の NOTICE）が対象を選ぶのと同じ関数**である —— ゲートが数えるものと
    ソースを配るものが食い違ってはいけない。
    """
    return sorted(
        {
            component["name"]
            for component in sbom["components"]
            if component["scope"] == "required" and gen_sbom.forced_copyleft(component)
        }
    )


def _unscanned_required(gen_sbom, sbom: dict) -> list[str]:
    """**copyleft 検査が見ていない ``required`` component**の名前。

    license を読めていない（``licenses`` が無い / 空 / ``unknown``）ものを拾い、理由つきで
    免除した分だけを除く。ここが空でないのに copyleft を語ると、それは
    「license を読めた範囲でしか見ていない」という #2128 の fail-open である。

    走査も免除も ``gen_sbom`` の関数（``has_unknown_license`` / ``license_exemption``）を使う。
    **検査側に別の走査も別の免除表も書かない** ―― どちらかが 2 か所にあると、片方だけが
    ``unknown`` を見落とす・片方だけに免除が足される（それが #2128 の原因だった）。免除は
    告知（#2096）も同じ規則を使うので、ここで独自に持つと 3 か所へ散る。
    """
    unscanned = []
    for component in sbom["components"]:
        if component["scope"] != "required" or not gen_sbom.has_unknown_license(component):
            continue
        if gen_sbom.license_exemption(component):
            continue
        if component["name"] in PENDING_LICENSE_GAPS:
            continue
        unscanned.append(component["name"])
    return sorted(unscanned)


class TestCycloneDXShape:
    def test_it_is_a_cyclonedx_bom(self, sbom):
        """CycloneDX として最低限の識別子を持つ。 # [LOGIC]"""
        assert sbom["bomFormat"] == "CycloneDX"
        assert sbom["specVersion"] == gen_sbom_spec_version()
        assert sbom["metadata"]["component"]["name"] == "doggies-desktop"

    def test_it_serialises_to_json(self, sbom):
        """丸ごと JSON にできる（非直列化可能な値を混ぜていない）。 # [LOGIC]"""
        assert json.loads(json.dumps(sbom, ensure_ascii=False))["bomFormat"] == "CycloneDX"

    def test_build_kind_is_recorded(self, gen_sbom):
        """配布形態（fat / slim）が metadata に出る（#1843 決定 10）。 # [LOGIC]"""
        for kind in ("fat", "slim"):
            bom = gen_sbom.build_sbom(build_kind=kind)
            assert _prop(bom["metadata"]["component"], "doggies:build-kind") == kind


def gen_sbom_spec_version() -> str:
    return _load_module().SPEC_VERSION


class TestOfficialPptxRouteIsGone:
    """#2946 AC-9: 公式 PPTX スキルの経路の部品は SBOM に載らない。残す依存は載る。"""

    def test_removed_parts_are_absent(self, sbom):
        names = {c["name"].lower() for c in sbom["components"]}
        ecosystems = {_prop(c, "doggies:ecosystem") for c in sbom["components"]}
        removed = {"libreoffice", "soffice", "poppler", "pdftoppm", "node", "document-skills", "pptxgenjs"}
        assert not removed & names
        assert not {"external-requirement", "runtime-resolved"} & ecosystems
        lockfiles = {_prop(c, "doggies:lockfile") for c in sbom["components"]}
        assert "scripts/deck-tools/package-lock.json" not in lockfiles
        props = {p["name"] for p in sbom["metadata"]["properties"]}
        assert not {"doggies:npm-deck-tools", "doggies:granted-official-skills", "doggies:declaration-check"} & props

    def test_kept_dependencies_are_present(self, sbom):
        names = {c["name"].lower() for c in sbom["components"]}
        assert {"python-pptx", "pypdfium2", "markitdown"} <= names


class TestDocumentIdentity:
    """**SBOM が「どの文書で、誰が作ったか」を名乗る**（#2160）。

    情シスは SBOM を目で読むより Dependency-Track のようなツールに取り込む。通し番号と
    提供者が空だと、取り込めても「不明」として扱われる（NTIA の最小要素が Supplier Name と
    Author of SBOM Data を挙げているのはそのため）。
    """

    def test_serial_number_is_an_rfc4122_urn(self, sbom):
        """``serialNumber`` が ``urn:uuid:`` + RFC 4122 の字形で出る。 # [LOGIC]"""
        assert re.fullmatch(
            r"urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
            sbom["serialNumber"],
        ), sbom["serialNumber"]
        assert sbom["version"] == 1

    def test_serial_number_is_deterministic_per_build(self, gen_sbom):
        """**同じ commit・同じ build-kind なら同じ値**、kind が変われば別の値。 # [LOGIC]

        #2127 の「生成はホストを見ない・決定論」に揃える（意思決定 1）。``uuid4`` だと
        同じビルドの再生成が別 BOM に見え、byte 比較の回帰ガードから外す必要が出る。
        """
        slim = [gen_sbom.build_sbom(build_kind="slim")["serialNumber"] for _ in range(2)]
        assert slim[0] == slim[1], "同じ入力で serialNumber が振れている（決定論が壊れた）"
        assert gen_sbom.build_sbom(build_kind="fat")["serialNumber"] != slim[0]

    def test_serial_number_namespace_is_frozen(self, gen_sbom):
        """namespace を動かしたら落ちる。 # [LOGIC]

        **変えると同じビルドの serialNumber が変わり、既に配った SBOM と別文書に見える。**
        値そのものを検査に書いて、意図しない変更が必ずレビューに出るようにする。
        """
        assert str(gen_sbom.SBOM_SERIAL_NAMESPACE) == "4008fcbb-8e39-4916-ab2e-2c781826e43b"

    def test_manufacturer_and_supplier_name_us(self, sbom):
        """BOM を作った組織と成果物の提供者に当社が入る。 # [LOGIC]"""
        for entity in (sbom["metadata"]["manufacturer"], sbom["metadata"]["component"]["supplier"]):
            assert entity["name"] == "Stellar AIz"
            assert "https://www.stellar-aiz.com" in entity["url"]

    def test_authors_and_deprecated_manufacture_are_absent(self, sbom):
        """``authors``（手作業の BOM 向け）と deprecated の ``manufacture`` は出さない。 # [LOGIC]

        schema の使い分けに従う。自動生成の BOM が ``authors`` を名乗ると「人が書いた」
        という誤った信頼を与える。
        """
        assert "authors" not in sbom["metadata"]
        assert "manufacture" not in sbom["metadata"]


class TestPinsComeFromTheSourceOfTruth:
    """pin をハードコードしていないことの回帰ガード。"""

    def test_every_declared_pin_resolves(self, gen_sbom):
        """``NON_LOCKFILE_PINS`` の全件が正本から読める。 # [LOGIC]"""
        for spec in gen_sbom.NON_LOCKFILE_PINS:
            path = gen_sbom.REPO_ROOT / spec["file"]
            # 落ちたときに原因を名指しできるだけの事実を出す（環境差で落ちたとき、
            # 「読めなかった」だけでは CI のログから理由が分からない）。
            diagnosis = (
                f"{spec['name']} を {spec['file']} から読めない / "
                f"REPO_ROOT={gen_sbom.REPO_ROOT} / exists={path.is_file()} / "
                f"size={path.stat().st_size if path.is_file() else '-'}"
            )
            assert gen_sbom._resolve_pin(spec) is not None, diagnosis

    def test_pin_files_exist(self, gen_sbom):
        """pin の在処が実在する（ファイルが動いたら落ちる）。 # [LOGIC]"""
        for spec in gen_sbom.NON_LOCKFILE_PINS:
            assert (REPO_ROOT / spec["file"]).is_file(), spec["file"]

    def test_unresolved_pin_is_reported_not_dropped(self, gen_sbom, monkeypatch):
        """読めない pin は**黙って消えず** ``unresolved`` に出る。 # [LOGIC]

        「SBOM に載っていない」と「SBOM が読めなかった」を区別できることが、監査の器の条件。
        """
        broken = ({**gen_sbom.NON_LOCKFILE_PINS[0], "pattern": r"NO_SUCH_PIN_(\d+)"},)
        monkeypatch.setattr(gen_sbom, "NON_LOCKFILE_PINS", broken)
        components, unresolved = gen_sbom._pinned_components()
        assert unresolved, "読めなかった pin が unresolved に出ていない"
        assert not [c for c in components if c["name"] == broken[0]["name"]]

    def test_unresolved_surfaces_in_metadata(self, gen_sbom, monkeypatch):
        """``unresolved`` が metadata まで届く（関数の戻り値で止まらない）。 # [LOGIC]"""
        monkeypatch.setattr(gen_sbom, "_ggml_models", lambda: [])
        bom = gen_sbom.build_sbom(build_kind="slim")
        assert "ggml" in (_prop(bom["metadata"], "doggies:unresolved") or "")


class TestItDoesNotOverstateWhatShips:
    def test_only_default_models_are_required(self, gen_sbom, sbom):
        """既定取得されるモデルだけ ``required``、他は ``optional``。 # [LOGIC]

        カタログには 6 件あるが既定で取るのは日本語 1 本だけ（#2050）。全件 required に
        すると成果物の中身を過大に申告する。
        """
        defaults = gen_sbom._default_model_keys()
        assert defaults, "既定モデル集合が読めていない"
        models = _by_eco(sbom, "model")
        assert models
        for component in models:
            key = component["name"].split(":", 1)[1]
            expected = "required" if key in defaults else "optional"
            assert component["scope"] == expected, component["name"]

    def test_default_models_match_what_setup_fetches(self, gen_sbom):
        """既定集合（ast で読む）が、取得の処理が既定の設定で取るモデルと同じ（#3172）。 # [LOGIC]"""
        from unittest.mock import patch

        from doggies.commands.shepherd import setup
        from doggies.models.settings import Settings

        with patch.object(Settings, "load_user", return_value=Settings()):
            fetched = set(setup.resolve_model_keys())
        assert gen_sbom._default_model_keys() == fetched

    def test_model_names_carry_the_declared_format(self, sbom):
        """部品の名前は取得物の名前と同じ ``{形式}:{キー}``（#3172）。 # [LOGIC]"""
        from doggies.models.transcription import MODELS

        names = {c["name"] for c in _by_eco(sbom, "model")}
        assert names == {f"{model.format}:{key}" for key, model in MODELS.items()}

    def test_dev_npm_is_excluded_not_dropped(self, sbom):
        """npm の dev 依存は ``scope=excluded`` で残る（消さない）。 # [LOGIC]"""
        npm = _by_eco(sbom, "npm")
        assert any(c["scope"] == "excluded" for c in npm), "dev 依存が 1 件も excluded になっていない"
        assert any(c["scope"] == "required" for c in npm)

    def test_shipped_python_includes_only_runtime_extras(self, gen_sbom, sbom):
        """出荷する windows-join とその実行時依存だけを追加する。 # [LOGIC]

        ``uv sync --extra build`` は「どうビルドするか」であって「何が出荷されるか」では
        ない。``build`` の中身（``pyinstaller`` と依存）はビルドツールで成果物に同梱され
        ないので、入れると「配布物に GPLv2 の pyinstaller が入っている」という嘘になる。
        """
        _, stats = gen_sbom._python_components()
        assert stats["shipped"] < stats["locked_total"]
        shipped, _ = gen_sbom._shipped_python_packages()
        names = {package["name"] for package in shipped.values()}
        assert {"cdp-use", "websockets"} <= names
        assert not {"playwright", "pyee", "greenlet"} & names
        assert "pyinstaller" not in names
        assert "Node.js" not in {c["name"] for c in sbom["components"]}
        assert "windows-join" not in stats["excluded_extras"]
        for extra in ("browser", "build", "dev"):
            assert extra in stats["excluded_extras"], extra

    def test_extras_required_by_a_dependency_are_followed(self, gen_sbom, monkeypatch, tmp_path):
        """依存の辺に付いた extra は辿り、root の extra は辿らない。 # [LOGIC]

        uv.lock は ``mcp`` → ``pyjwt[crypto]`` の中身を辺ではなく ``pyjwt`` の
        ``optional-dependencies`` に置く。``dependencies`` だけを辿っていたため、sidecar に
        同梱される ``cryptography`` が SBOM とスキャンから抜けていた。
        """
        (tmp_path / "uv.lock").write_text(
            """
[[package]]
name = "app"
version = "0.1.0"
source = { editable = "." }
dependencies = [{ name = "mcp" }]
[package.optional-dependencies]
build = [{ name = "pyinstaller" }]

[[package]]
name = "mcp"
version = "1.0.0"
dependencies = [{ name = "pyjwt", extra = ["crypto"] }]

[[package]]
name = "pyjwt"
version = "2.0.0"
[package.optional-dependencies]
crypto = [{ name = "cryptography" }]
docs = [{ name = "sphinx" }]

[[package]]
name = "cryptography"
version = "50.0.0"
dependencies = [{ name = "cffi" }]

[[package]]
name = "cffi"
version = "2.0.0"

[[package]]
name = "sphinx"
version = "8.0.0"

[[package]]
name = "pyinstaller"
version = "6.0.0"
""",
            encoding="utf-8",
        )
        monkeypatch.setattr(gen_sbom, "REPO_ROOT", tmp_path)

        shipped, stats = gen_sbom._shipped_python_packages()

        assert {pkg["name"] for pkg in shipped.values()} == {"mcp", "pyjwt", "cryptography", "cffi"}
        assert stats["excluded_extras"] == ["build"]

    def test_all_resolution_forks_of_a_package_are_followed(self, gen_sbom, monkeypatch, tmp_path):
        """``uv.lock`` が同じ名前を複数回持つとき、**どの fork の辺も辿る**。 # [LOGIC]

        uv は解決を fork することがあり、``resolution-markers`` の違う同名エントリが並ぶ。
        初版は ``{p["name"]: p}`` と名前で dict にしていたので後勝ちで片方が消え、消えた側の
        依存が出荷集合に一度も入らなかった。実測（``onnxruntime`` 1.20.1 / 1.26.0）では
        Windows sidecar に入っている 6 件が SBOM・週次スキャン・台帳から丸ごと抜けていた
        —— ``--diff-bundle`` が run 35048498848 で方向 1 に 3 件出して見つけた。
        """
        (tmp_path / "uv.lock").write_text(
            """
[[package]]
name = "app"
version = "0.1.0"
source = { editable = "." }
dependencies = [{ name = "forked" }]

[[package]]
name = "forked"
version = "1.0.0"
resolution-markers = ["sys_platform == 'win32'"]
dependencies = [{ name = "win-only", marker = "sys_platform == 'win32'" }]

[[package]]
name = "forked"
version = "2.0.0"
resolution-markers = ["sys_platform != 'win32'"]
dependencies = [{ name = "posix-only" }]

[[package]]
name = "win-only"
version = "3.0.0"

[[package]]
name = "posix-only"
version = "4.0.0"
""",
            encoding="utf-8",
        )
        monkeypatch.setattr(gen_sbom, "REPO_ROOT", tmp_path)

        shipped, stats = gen_sbom._shipped_python_packages()

        assert set(shipped) == {"forked@1.0.0", "forked@2.0.0", "win-only@3.0.0", "posix-only@4.0.0"}
        assert stats["forked"] == ["forked"], "fork した名前を統計に残していない"

    def test_a_fork_states_the_marker_it_entered_under(self, gen_sbom, sbom):
        """どの marker で出荷集合に入ったかを component に残す（原則 5）。 # [LOGIC]

        同名で版違いの component が 2 つ並ぶので、読み手がどちらがどの platform のものか
        分からないと「重複して申告している」と読まれる。**scope は両方 required のまま**で、
        platform ごとに SBOM を分けない（過大申告は安全側）。
        """
        forks = [c for c in _by_eco(sbom, "pypi") if c["name"] == "magika"]
        assert len(forks) == 2, "resolution fork の片方が消えている"
        assert {c["scope"] for c in forks} == {"required"}
        markers = {c["version"]: _prop(c, "doggies:resolution-markers") or "" for c in forks}
        assert all(markers.values()), "どの fork で入ったかが読めない"
        assert "sys_platform == 'win32'" in markers["0.6.2"]
        assert "sys_platform != 'win32'" in markers["0.6.3"]

    def test_cpu_runtime_is_shared_by_both_platforms(self, sbom):
        """両 OS で同版を同梱し、旧認識器専用の依存を残さない。"""
        packages = {c["name"]: c for c in _by_eco(sbom, "pypi")}
        assert packages["onnxruntime"]["version"] == "1.32.0"
        for name in ("onnxruntime", "onnx-asr", "numpy"):
            assert packages[name]["scope"] == "required"
        assert not {"transcribe-cpp", "transcribe-cpp-native", "coloredlogs"} & packages.keys()

    def test_cryptography_ships_via_mcp_crypto(self, sbom):
        """実 lockfile で ``cryptography`` が ``required`` に載る。 # [LOGIC]"""
        pypi = {c["name"]: c["scope"] for c in _by_eco(sbom, "pypi")}
        assert pypi.get("cryptography") == "required"

    def test_build_tools_are_not_listed_as_shipped(self, sbom):
        """``pyinstaller`` 等のビルドツールが出荷物として出ない。 # [LOGIC]

        実測で ``pyinstaller`` は GPLv2-or-later（例外条項付き）。出荷物として列挙すると
        ライセンス評価を誤らせる。
        """
        names = {c["name"] for c in _by_eco(sbom, "pypi")}
        assert not names & {"pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "macholib"}

    def test_foreign_platform_packages_are_excluded(self, sbom):
        """配布対象外の platform 専用 package は ``required`` にしない。 # [LOGIC]

        ``@img/sharp-libvips-linux-s390x`` や ``@esbuild/android-arm`` は macOS / Windows の
        どちらにも絶対に入らない。実測で 71 件が誤って ``required`` になっていた。
        """
        for component in _by_eco(sbom, "npm"):
            declared = _prop(component, "doggies:os")
            if not declared:
                continue
            positive = {name for name in declared.split(",") if not name.startswith("!")}
            if positive and not (positive & {"darwin", "win32"}):
                assert component["scope"] == "excluded", f"{component['name']} (os={declared})"


_AND_EXPRESSION_WITH_A_CHOICE = "MIT AND (Artistic-1.0-Perl OR GPL-1.0-or-later) AND GPL-3.0-or-later"


class TestLicenseGateIsFailClosed:
    """**license を読めなかった component を「GPL でない」と見なさない**（#2128）。

    ここに在る検査の主題は copyleft そのものではなく、**copyleft 検査が全数を見ていること**
    である。以前は ``licenses`` が空の component を走査が 0 周して素通りしていたので、
    「GPL でないことを確認した」と「GPL かどうか確認できなかった」が同じ緑になっていた。
    守りたいもの（気づかずに入る copyleft）がちょうど検査の外に落ちる構造で、実際に
    ``PortableGit``（GPL-2.0-only ＋ GPL-3.0 系）が緑のまま通っていた。

    免除は ``LICENSE_EXEMPT_ECOSYSTEMS``（ecosystem 単位）と ``PENDING_LICENSE_GAPS``
    （名前・理由・所有 Issue つき）にしか書けない。どちらも**理由が無い項目を置けない**。
    """

    def test_no_required_component_escapes_the_license_check(self, gen_sbom, sbom):
        """**fail-closed。** 理由なく license を読めない ``required`` が 1 件でもあれば落ちる。 # [LOGIC]"""
        unscanned = _unscanned_required(gen_sbom, sbom)
        assert unscanned == [], (
            "license を読めていない required component が検査の外にある（#2128 の fail-open）。"
            "台帳（scripts/license-ledger.json）を埋めるか、理由つきで "
            f"LICENSE_EXEMPT_ECOSYSTEMS / PENDING_LICENSE_GAPS へ書くこと: {unscanned}"
        )

    def test_bundled_is_never_exempt(self, gen_sbom):
        """``bundled`` を ecosystem 単位で免除しない。 # [LOGIC]

        同梱物がまさに一番危ない（``PortableGit`` / ``node`` / モデル重み）。ここを免除すると
        本 Issue の穴がそのまま戻る。
        """
        assert "bundled" not in gen_sbom.LICENSE_EXEMPT_ECOSYSTEMS
        assert "model" not in gen_sbom.LICENSE_EXEMPT_ECOSYSTEMS

    def test_every_exemption_states_a_reason(self, gen_sbom, sbom):
        """免除に理由が書かれ、かつ**実在する ecosystem を指している**。 # [LOGIC]

        理由の無い免除は暗黙の除外と同じ。実在しない ecosystem の免除は腐った台帳で、
        「何を免除しているのか」が読めなくなる。
        """
        present = {_prop(c, "doggies:ecosystem") for c in sbom["components"]}
        for eco, reason in gen_sbom.LICENSE_EXEMPT_ECOSYSTEMS.items():
            assert len(reason) > 20, eco
            assert eco in present, f"{eco} は SBOM に存在しない ecosystem（台帳が腐っている）"

    def test_pending_gaps_are_still_gaps(self, gen_sbom, sbom):
        """**保留台帳は縮むしかない。** 解消済みの項目が残っていたら落ちる。 # [LOGIC]

        これが無いと保留台帳が「fail-open を書き写す場所」に退化する。解消したら消す、
        消し忘れたら落ちる、という一方通行にしておく。
        """
        for name, reason in PENDING_LICENSE_GAPS.items():
            matches = [c for c in sbom["components"] if c["name"] == name and c["scope"] == "required"]
            assert matches, f"{name} は required に存在しない。PENDING_LICENSE_GAPS から消すこと"
            still_unknown = [c for c in matches if gen_sbom.has_unknown_license(c)]
            assert still_unknown, f"{name} の license は読めるようになった。PENDING_LICENSE_GAPS から消すこと"
            # 所有が書いていない保留は「誰も直さない保留」になる。
            assert "#" in reason, f"{name} の保留理由に所有 Issue が無い"

    def test_shipped_copyleft_is_visible(self, gen_sbom, sbom):
        """**実際に配布される copyleft が ``required`` として見える。** # [LOGIC]

        SBOM が copyleft を隠さないことの回帰ガード。現在は MPL-2.0（``certifi`` /
        ``lightningcss`` / ``@resvg/resvg-js`` / cargo の ``cssparser`` 等）が該当する。

        **かつては LGPL-3.0 もここに出ていた**（``@img/sharp-libvips-*``。#1618 以降ずっと
        配布されていたのを SBOM の集計で発見した）。#2100 でラスタライザを
        ``@resvg/resvg-js``（MPL-2.0）へ置き換えて消えたが、**隠していないことの検査は残す** ——
        次に copyleft の依存が入ったとき、それが見えることが本検査の目的だから。

        **「見えている」は全数を見た上でしか言えない**（#2128）ので、走査漏れが無いことを
        先に確定させる。
        """
        assert _unscanned_required(gen_sbom, sbom) == [], "走査対象に漏れがあるので copyleft の可視性を主張できない"
        shipped = [
            c["name"]
            for c in sbom["components"]
            if c["scope"] == "required" and any("MPL" in t or "GPL" in t for t in gen_sbom.component_licenses(c))
        ]
        assert shipped, "配布される copyleft が 1 件も見えていない（集計が壊れた疑い）"

    def test_no_component_forces_a_gpl_obligation(self, gen_sbom, sbom):
        """**認知していない GPL 義務が出荷集合に無い。** # [LOGIC]

        単独で GPL / LGPL / AGPL を宣言している依存が ``scope=required`` に入り、かつ
        ``ACKNOWLEDGED_GPL_OBLIGATIONS`` に無ければ落ちる。``MIT OR Apache-2.0 OR
        LGPL-2.1-or-later`` のような**選択式は他を選べる**ので対象外（実測で ``r-efi``）。

        **これは「GPL を使ってはならない」という規範ではない。** 負うなら告知・ソース提供の
        作業が要る（#2096）ので、**気づかずに入ることだけ**を防ぐ。

        以前はここが fail-open だった —— license を読めなかった component を走査が 0 周して
        「GPL でない」と見なしていた（#2128）。**走査漏れが無いことを先に確定させる。**
        """
        assert _unscanned_required(gen_sbom, sbom) == [], "未検査の component を『GPL でない』と見なしてはいけない"
        unacknowledged = [name for name in _forced_gpl(gen_sbom, sbom) if name not in ACKNOWLEDGED_GPL_OBLIGATIONS]
        assert unacknowledged == [], (
            "認知していない GPL 系の依存が入った。外すか、理由と所有 Issue を添えて "
            f"ACKNOWLEDGED_GPL_OBLIGATIONS へ書くこと（#2096 の対応が要る）: {unacknowledged}"
        )

    def test_acknowledged_obligations_shrink_only(self, gen_sbom, sbom):
        """**認知台帳は縮むしかない。** 負わなくなった名前が残っていたら落ちる。 # [LOGIC]

        これが無いと台帳が「fail-open を書き写す場所」に退化する。#2161 が同梱範囲を絞れば
        ここが落ちるので、消し忘れに気づける。
        """
        forced = set(_forced_gpl(gen_sbom, sbom))
        stale = sorted(name for name in ACKNOWLEDGED_GPL_OBLIGATIONS if name not in forced)
        assert stale == [], f"GPL 義務が無くなった。ACKNOWLEDGED_GPL_OBLIGATIONS から消すこと: {stale}"

    def test_every_acknowledged_obligation_names_an_owner(self):
        """認知には理由と所有 Issue が要る（誰も直さない認知を置かない）。 # [LOGIC]"""
        for name, reason in ACKNOWLEDGED_GPL_OBLIGATIONS.items():
            assert len(reason) > 20 and "#" in reason, name

    def test_an_unacknowledged_gpl_breaks_the_gate(self, gen_sbom, sbom):
        """**ゲートが実際に落ちる**ことの検査（台帳に無い GPL を注入する）。 # [LOGIC]"""
        injected = {
            "type": "library",
            "name": "totally-new-gpl-thing",
            "version": "1.0.0",
            "scope": "required",
            "licenses": [{"license": {"id": "AGPL-3.0-only"}}],
            "properties": [{"name": "doggies:ecosystem", "value": "pypi"}],
        }
        forged = {**sbom, "components": [*sbom["components"], injected]}
        forced = _forced_gpl(gen_sbom, forged)
        assert "totally-new-gpl-thing" in forced
        assert [name for name in forced if name not in ACKNOWLEDGED_GPL_OBLIGATIONS] == ["totally-new-gpl-thing"]

    @pytest.mark.parametrize(
        ("expression", "forced"),
        [
            ("GPL-3.0-or-later", True),
            ("GPL-2.0-or-later WITH GCC-exception-3.1", True),
            ("MIT", False),
            ("MIT OR Apache-2.0 OR LGPL-2.1-or-later", False),
            ("(MIT OR GPL-3.0-or-later)", False),
            (_AND_EXPRESSION_WITH_A_CHOICE, True),
            ("(MIT OR GPL-3.0-or-later) AND Apache-2.0", False),
            ("(GPL-3.0-only AND LGPL-2.1-only) OR (MIT AND Apache-2.0)", False),
            ("(GPL-3.0-only AND MIT) OR (LGPL-2.1-only AND Apache-2.0)", True),
            ("MIT OR (Apache-2.0 AND GPL-3.0-or-later)", False),
        ],
    )
    def test_the_expression_rule_is_or_chooses_and_accumulates(self, gen_sbom, expression, forced):
        """**どの選択肢を採っても GPL を負うか**を式の構造で決める（#2186）。 # [LOGIC]

        ``OR`` は 1 つ選べばよいので全選択肢が負うときだけ forced、``AND`` は全部を負うので
        1 項でも負えば forced。括弧の中は同じ規則で再帰する。**式の規則の正本はこの表**で、
        下の検査は同じ規則が component まで結線されていることだけを見る。
        """
        assert gen_sbom.forced_copyleft_expression(expression) is forced

    def test_an_or_inside_an_and_expression_does_not_open_the_gate(self, gen_sbom, sbom):
        """**連結式の中の 1 つの選択肢でゲートが開かない**（#2186）。 # [LOGIC]

        親 ``PortableGit`` の ``licenses`` は子の SPDX を ``AND`` で連結した 1 本の式である。
        以前の判定（``" OR " not in text``）だと、子が 1 つでも ``A OR B`` を宣言していれば
        式全体が「選択式」とみなされ、**親がゲートを一度も通らなかった**。純粋な選択式
        （実測では ``r-efi``）を巻き込んでいないことも同時に見る —— 巻き込めば
        **負っていない義務を告知（#2096）に書く**ことになる。
        """

        def forged_component(name: str, expression: str) -> dict:
            return {
                "type": "library",
                "name": name,
                "version": "1.0.0",
                "scope": "required",
                "licenses": [{"expression": expression}],
                "properties": [{"name": "doggies:ecosystem", "value": "msys2"}],
            }

        forged = {
            **sbom,
            "components": [
                *sbom["components"],
                forged_component("forged-bundle-parent", _AND_EXPRESSION_WITH_A_CHOICE),
                forged_component("forged-pure-choice", "MIT OR Apache-2.0 OR LGPL-2.1-or-later"),
            ],
        }
        assert [name for name in _forced_gpl(gen_sbom, forged) if name.startswith("forged-")] == [
            "forged-bundle-parent"
        ]

    def test_an_unreadable_license_breaks_the_gate(self, gen_sbom, sbom, monkeypatch):
        """**ゲートが実際に落ちる**ことの検査（fail-closed の対偶）。 # [LOGIC]

        「落ちるはずだ」と書いてあるだけの検査は、落ちないことに気づけない。台帳を空に
        して pypi が読めない状況を作り、ゲートが本当に落ちるのを確かめる。
        """
        monkeypatch.setattr(gen_sbom, "_load_license_ledger", lambda *a, **k: {})
        broken = gen_sbom.build_sbom(build_kind="slim")
        unscanned = _unscanned_required(gen_sbom, broken)
        assert unscanned, "license を読めなくしてもゲートが落ちない（fail-open のまま）"
        assert len(unscanned) > 500, f"pypi・cargo の全件が検査対象に入るはず: {len(unscanned)} 件"


class TestHashes:
    def test_unknown_hash_formats_are_dropped_not_mislabelled(self, gen_sbom):
        """読めない hash 形式は捨てる（偽の alg を付けない）。 # [LOGIC]"""
        assert gen_sbom._cdx_hashes(["md5-abc", "", "wat"]) == []
        assert gen_sbom._cdx_hashes(["sha256:ab"]) == [{"alg": "SHA-256", "content": "ab"}]
        # 長さが SHA-512（64 byte）に合わない base64 は捨てる（偽の桁数を出さない）。
        assert gen_sbom._cdx_hashes(["sha512-Zm9v"]) == []

    def test_npm_integrity_is_emitted_as_hex(self, gen_sbom):
        """**npm の base64 ``integrity`` を hex にして出す**（#2160）。 # [LOGIC]

        CycloneDX の ``hashes[].content`` は hex 固定で、base64 のまま出すと取り込み側が
        hash を読めない。実測で npm の 609 件すべてが schema 違反だった。base64 は生の
        digest なので、hex 化は無損失な表記の変換である。
        """
        digest = bytes(range(64))
        encoded = base64.b64encode(digest).decode()
        assert gen_sbom._cdx_hashes([f"sha512-{encoded}"]) == [{"alg": "SHA-512", "content": digest.hex()}]

    def test_every_shipped_hash_matches_its_algorithm_width(self, sbom):
        """``alg`` と桁数が合う（SHA-256 = 64 桁 / SHA-512 = 128 桁の hex）。 # [LOGIC]

        schema 検証とは別に持つ。桁数の不一致は「hash が入っている」ように見えて
        照合に使えない —— 取り込み側で静かに落ちる種類の嘘である。
        """
        widths = {"SHA-256": 64, "SHA-512": 128}
        for component in sbom["components"]:
            for entry in component.get("hashes") or []:
                assert re.fullmatch(r"[a-f0-9]+", entry["content"]), (component["name"], entry)
                assert len(entry["content"]) == widths[entry["alg"]], (component["name"], entry)

    def test_hashes_actually_ship(self, sbom):
        """hex 化で hash を取りこぼしていない（全部捨てたら緑になる検査を防ぐ）。 # [LOGIC]"""
        hashed = [c for c in sbom["components"] if c.get("hashes")]
        assert len(hashed) > 500, f"hash を持つ component が激減している: {len(hashed)} 件"
        assert any(h["alg"] == "SHA-512" for c in hashed for h in c["hashes"]), "npm の SHA-512 が全部落ちた"


CYCLONEDX_FIXTURES = REPO_ROOT / "tests" / "scripts" / "fixtures" / "cyclonedx"


def _cyclonedx_validator():
    """``bom-1.6.schema.json`` の validator。**``$ref`` をローカルで解決する。**

    ``spdx.schema.json`` への外部 ``$ref`` を registry に登録してからでないと、jsonschema が
    取得しに行こうとする。**テストがネットワークに触れてはならない**ので、``$id`` と相対
    パスの両方の鍵で同じ resource を引けるようにしておく。

    ``referencing`` は ``jsonschema`` 4.18+ の必須依存（``pyproject.toml`` の
    ``jsonschema>=4.18`` がそれを保証する）。doggies の直接依存には足さない —— これを
    import するのはテストだけである。
    """
    from jsonschema import Draft7Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT7

    spdx = Resource.from_contents(
        json.loads((CYCLONEDX_FIXTURES / "spdx.schema.json").read_text(encoding="utf-8")),
        default_specification=DRAFT7,
    )
    registry = Registry().with_resources(
        [("http://cyclonedx.org/schema/spdx.schema.json", spdx), ("spdx.schema.json", spdx)]
    )
    schema = json.loads((CYCLONEDX_FIXTURES / "bom-1.6.schema.json").read_text(encoding="utf-8"))
    return Draft7Validator(schema, registry=registry)


class TestCycloneDXSchema:
    """**生成した SBOM が CycloneDX 1.6 の JSON Schema に通る**（#2160 の意思決定 5）。

    目的は Dependency-Track への取り込みなので、schema 妥当性は完成条件である。この検査は
    doggies の意図ではなく **CycloneDX が言っていること**を見る —— 特に
    ``spdx.schema.json`` が有効な SPDX id を列挙しているので、``PSF`` / ``PSFL`` のような
    **存在しない id** を機械で止められる（#2127 と #2160 で実際に踏んだ）。

    導入時に既存の出力から 613 件の違反が出た（npm の base64 hash 609 / ``PSFL`` 1 /
    ``LicenseRef-*`` 3 種）。すべて #2160 以前からの違反で、同じ PR で直してある。
    """

    @pytest.mark.parametrize("build_kind", ["slim", "fat"])
    def test_the_generated_bom_validates(self, gen_sbom, build_kind):
        """``slim`` / ``fat`` のどちらの出力も schema に通る。 # [LOGIC]"""
        errors = sorted(_cyclonedx_validator().iter_errors(gen_sbom.build_sbom(build_kind=build_kind)), key=str)
        assert errors == [], "\n".join(f"{'/'.join(str(p) for p in e.absolute_path)}: {e.message}" for e in errors[:20])

    def test_the_validator_actually_rejects(self, gen_sbom, sbom):
        """**検査が実際に落ちる**ことの対偶（通らない値を注入する）。 # [LOGIC]

        「通っている」と書いてあるだけの検査は、通らなくなったことに気づけない。#2160 で
        実際に踏んだ 2 種（存在しない SPDX id と hex でない hash）で確かめる。
        """
        validator = _cyclonedx_validator()
        forged = {
            **sbom,
            "components": [
                *sbom["components"],
                {
                    "type": "library",
                    "name": "not-a-real-spdx-id",
                    "version": "1.0.0",
                    "licenses": [{"license": {"id": "PSFL"}}],
                    "hashes": [{"alg": "SHA-512", "content": "not-hex=="}],
                },
            ],
        }
        assert list(validator.iter_errors(forged)), "存在しない SPDX id と hex でない hash が素通りした"

    def test_the_vendored_schemas_are_what_we_fetched(self):
        """vendor した原本が改変されていない（取得元・取得日・sha256 が脇にある）。 # [LOGIC]

        原本のままであることが、この検査が「CycloneDX が言っていること」を見ている根拠に
        なる。手が入ると、通らないものを通す方向に緩められても気づけない。
        """
        sources = (CYCLONEDX_FIXTURES / "SOURCES.md").read_text(encoding="utf-8")
        assert "https://cyclonedx.org/schema/bom-1.6.schema.json" in sources
        assert "https://cyclonedx.org/schema/spdx.schema.json" in sources
        assert "2026-09-16" in sources
        for name in ("bom-1.6.schema.json", "spdx.schema.json"):
            digest = hashlib.sha256((CYCLONEDX_FIXTURES / name).read_bytes()).hexdigest()
            assert digest in sources, f"{name} が SOURCES.md の sha256 と一致しない（改変された）"

    def test_the_spdx_reference_is_resolved_locally(self, gen_sbom):
        """SPDX の ``enum`` が本当に効いている（``$ref`` が黙って無視されていない）。 # [LOGIC]

        registry の登録に失敗しても、実装によっては ``$ref`` を素通りさせて全部緑になる。
        **enum が効いていること**を、存在しない id が弾かれる形で確かめる。
        """
        spdx = json.loads((CYCLONEDX_FIXTURES / "spdx.schema.json").read_text(encoding="utf-8"))
        assert "PSF-2.0" in spdx["enum"] and "PSFL" not in spdx["enum"]
        assert gen_sbom.UNKNOWN_LICENSE not in spdx["enum"], "LicenseRef は id の一覧に無い（name へ逃がす根拠）"
        errors = list(_cyclonedx_validator().iter_errors({**_minimal_bom(), "components": [_component("PSFL")]}))
        assert errors, "spdx.schema.json の enum が効いていない（$ref の解決に失敗している）"
        assert not list(_cyclonedx_validator().iter_errors({**_minimal_bom(), "components": [_component("MIT")]}))


def _minimal_bom() -> dict:
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1}


def _component(license_id: str) -> dict:
    return {"type": "library", "name": "probe", "version": "1.0.0", "licenses": [{"license": {"id": license_id}}]}


class TestBundlingIntoTheArtifact:
    def test_write_sbom_writes_a_file(self, gen_sbom, tmp_path):
        """``write_sbom`` が ``sbom.cdx.json`` を書く（spec が datas で同梱する対象）。 # [LOGIC]"""
        path = gen_sbom.write_sbom(tmp_path)
        assert path.name == "sbom.cdx.json"
        assert json.loads(path.read_text(encoding="utf-8"))["bomFormat"] == "CycloneDX"

    def test_build_kind_comes_from_env(self, gen_sbom, tmp_path, monkeypatch):
        """``DOGGIES_BUILD_KIND`` で fat / slim を切り替えられる（#1843 決定 10）。 # [LOGIC]"""
        monkeypatch.setenv("DOGGIES_BUILD_KIND", "fat")
        bom = json.loads(gen_sbom.write_sbom(tmp_path).read_text(encoding="utf-8"))
        assert _prop(bom["metadata"]["component"], "doggies:build-kind") == "fat"

    def test_invalid_build_kind_is_rejected(self, gen_sbom, tmp_path):
        """未知の配布形態は黙って通さない。 # [LOGIC]"""
        with pytest.raises(ValueError):
            gen_sbom.write_sbom(tmp_path, build_kind="chonky")


class TestLicenses:
    """ライセンスの取得と、**取れなかったことの開示**（#2052 / #2127）。

    lockfile が license を持つのは npm だけである（実測: uv.lock / Cargo.lock は 0 件）。
    足りない分は**台帳**（``scripts/license-ledger.json``）から読む —— かつては
    ビルドホスト（``importlib.metadata`` / ``~/.cargo/registry``）から読んでいて、
    同じ commit から実行環境ごとに違う SBOM が出ていた（#2127）。
    そのとき**黙って license 無しにしない**ことがこの class の主題。
    """

    def test_npm_licenses_come_from_the_lockfile(self, sbom, gen_sbom):
        """npm は lockfile に license があるので必ず取れる。 # [LOGIC]

        **``licenses`` キーの有無で数えない。** 現在は読めなかった component も
        ``unknown`` 付きでキーを持つので、キーの有無を見ると全件通って検査が空回りする
        （#2128 の fail-open と同じ構造）。
        """
        npm = _by_eco(sbom, "npm")
        assert npm
        unknown = [c["name"] for c in npm if gen_sbom.has_unknown_license(c)]
        assert unknown == [], f"npm の license は lockfile に 100% あるはず: {unknown[:10]}"

    def test_coverage_is_disclosed(self, sbom):
        """取得率が metadata に出る（取れなかったことを隠さない）。 # [LOGIC]"""
        coverage = _prop(sbom["metadata"], "doggies:license-coverage")
        assert coverage
        for eco in ("pypi", "npm", "cargo"):
            assert eco in coverage
        assert _prop(sbom["metadata"], "doggies:license-sources")

    def test_compound_expressions_use_expression_not_id(self, gen_sbom):
        """SPDX の複合式は ``expression`` へ（``id`` に入れると仕様違反）。 # [LOGIC]"""
        assert gen_sbom._cdx_license("MIT") == [{"license": {"id": "MIT"}}]
        assert gen_sbom._cdx_license("MIT OR Apache-2.0") == [{"expression": "MIT OR Apache-2.0"}]
        assert gen_sbom._cdx_license("Apache-2.0 WITH LLVM-exception") == [
            {"expression": "Apache-2.0 WITH LLVM-exception"}
        ]

    def test_free_text_goes_to_name_not_id(self, gen_sbom):
        """SPDX で表せない自由文は ``license.name`` へ（``id`` に入れない）。 # [LOGIC]

        実測で ``GNU General Public License v2 (GPLv2)`` のような Trove classifier 由来の
        綴りが 27 件あった。``id`` に入れると厳密な SPDX バリデータが弾く。
        """
        assert gen_sbom._cdx_license("Some Vendor License") == [{"license": {"name": "Some Vendor License"}}]
        # 既知の別名は SPDX へ寄せる
        assert gen_sbom._cdx_license("GNU General Public License v2 (GPLv2)") == [{"license": {"id": "GPL-2.0-only"}}]
        assert gen_sbom._cdx_license("MIT/Apache-2.0") == [{"expression": "MIT OR Apache-2.0"}]

    def test_blank_license_is_dropped(self, gen_sbom):
        """空文字列で ``licenses`` を作らない。 # [LOGIC]"""
        assert gen_sbom._cdx_license(None) == []
        assert gen_sbom._cdx_license("  ") == []

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # cargo の旧慣習 `A/B` は選択（OR）。空白入りの綴りも実在する。
            ("Apache-2.0/MIT", [{"expression": "Apache-2.0 OR MIT"}]),
            ("Apache-2.0 / MIT", [{"expression": "Apache-2.0 OR MIT"}]),
            ("BSD-3-Clause/MIT", [{"expression": "BSD-3-Clause OR MIT"}]),
            ("Unlicense/MIT", [{"expression": "Unlicense OR MIT"}]),
            # pypi の綴り違い。
            ("Apache 2.0", [{"license": {"id": "Apache-2.0"}}]),
            ("Apache License 2.0", [{"license": {"id": "Apache-2.0"}}]),
            ("3-Clause BSD License", [{"license": {"id": "BSD-3-Clause"}}]),
            # MSYS2 / Arch の旧識別子。
            ("PerlArtistic", [{"license": {"id": "Artistic-1.0-Perl"}}]),
        ],
    )
    def test_measured_spellings_reach_spdx(self, gen_sbom, raw, expected):
        """実測で出てきた綴りが SPDX へ寄る（#2160）。 # [LOGIC]"""
        assert gen_sbom._cdx_license(raw) == expected

    @pytest.mark.parametrize("raw", ["LicenseRef-Sqlite", "LicenseRef-OpenSSH", "LicenseRef-see-license-file"])
    def test_license_ref_goes_to_name_not_id(self, gen_sbom, raw):
        """**``LicenseRef-`` は ``license.id`` に入れられない**（#2160）。 # [LOGIC]

        SPDX の式としては妥当な字形だが、CycloneDX の ``license.id`` は SPDX の id 一覧
        （``spdx.schema.json`` の enum）だけを受け取る。字形で通していたので schema 検証で
        実測 3 件が弾かれた。``license.name`` へ逃がすのが正しい。
        """
        assert gen_sbom._cdx_license(raw) == [{"license": {"name": raw}}]

    def test_unknown_license_lives_in_name_and_the_gate_still_sees_it(self, gen_sbom, monkeypatch):
        """``unknown`` を ``name`` へ移しても fail-closed の走査が同じ意味で動く。 # [LOGIC]

        置き場所を変えたときに壊れうるのは **#2128 の fail-closed そのもの**である。
        ``component_licenses()`` が ``id`` / ``name`` / ``expression`` を同じに畳むことが
        根拠なので、走査を使う側（``has_unknown_license`` / ``_license_gaps`` /
        ``_unscanned_required``）が全部同じ答えを返すことを台帳を空にして確かめる。
        """
        assert gen_sbom._cdx_licenses_or_unknown(None) == {
            "licenses": [{"license": {"name": gen_sbom.UNKNOWN_LICENSE}}]
        }
        monkeypatch.setattr(gen_sbom, "_load_license_ledger", lambda *a, **k: {})
        broken = gen_sbom.build_sbom(build_kind="slim")
        pypi = _by_eco(broken, "pypi")
        assert pypi
        assert all(gen_sbom.component_licenses(c) == [gen_sbom.UNKNOWN_LICENSE] for c in pypi)
        assert all(gen_sbom.has_unknown_license(c) for c in pypi)
        assert len(gen_sbom._license_gaps(broken["components"])) > 500
        assert len(_unscanned_required(gen_sbom, broken)) > 500

    @pytest.mark.parametrize("raw", ["GPL", "LGPL", "BSD", "Apache", "custom", "custom:BSD"])
    def test_ambiguous_spellings_are_never_guessed(self, gen_sbom, raw):
        """**版・条項が読めない綴りは推測しない**（#2160 の意思決定 3）。 # [LOGIC]

        ``GPL`` を ``GPL-3.0-or-later`` に寄せるのは嘘になりうる（2.0 かもしれない）。
        別名表に足さないことがそのまま「寄せない」になる、という構造を固定する ——
        ふるい（``_msys2_resolved_licenses``）は別名表に在る綴りだけを SPDX 側へ通す。
        """
        assert raw not in gen_sbom._LICENSE_ALIASES
        spdx, freeform = gen_sbom._msys2_resolved_licenses({"licenses": [], "license_names": [raw]})
        assert (spdx, freeform) == ([], [raw])
        assert gen_sbom._msys2_component_licenses({"licenses": [], "license_names": [raw]}) == {
            "licenses": [{"license": {"name": raw}}]
        }

    def test_no_free_text_license_survives_into_the_shipped_set(self, sbom):
        """``required`` に ``license.name``（自由文）が **1 件も残らない**。 # [LOGIC]

        実測（main = ``e5f6cf4b``）では自由文 56 件（cargo 8 / pypi 6 / msys2 42）だった。
        別名表と台帳で cargo・pypi が 0 件になり、msys2 の ``PerlArtistic`` 9 件も寄った。
        残っていた 33 件は**版・条項が読めない**もので、#2161 の最小化が 4 件まで消し、
        最後の 4 件（``BSD`` / ``GPL`` ×2 / ``LGPL``）を #2096 が人の上流確認
        （``MSYS2_LICENSE_OVERRIDES``）で SPDX へ寄せた。``LicenseRef-OpenSSH`` /
        ``LicenseRef-Sqlite`` は閉包の外なので #2161 で一緒に消えている。

        **0 件であることに意味がある。** 自由文には SPDX の標準本文が存在しないので、1 件でも
        残るとその部品の license 本文を配布物に同梱できない（告知の穴 = #2096 の主題）。
        **推測で寄せる**のはここでの解決ではない —— 寄せ方の規則は上の 2 つの test が固定する。
        """
        leftovers: dict[str, list[str]] = {}
        for component in sbom["components"]:
            if component["scope"] != "required":
                continue
            for entry in component.get("licenses") or []:
                if name := entry.get("license", {}).get("name"):
                    leftovers.setdefault(_prop(component, "doggies:ecosystem") or "?", []).append(name)
        assert leftovers == {}, f"license.name が残っている（本文を同梱できない）: {leftovers}"

    def test_the_alias_table_reaches_the_bundled_packages(self, gen_sbom, monkeypatch):
        """**別名表を足したら次の生成から効く**（台帳を取り直さなくても）。 # [LOGIC]

        ``portable-git-inventory.json`` の振り分けは ``--refresh-portable-git`` を回した
        時点の別名表で決まっている。生成時に寄せ直さないと、別名表が唯一の正本でなくなる。

        閉包へ絞った（#2161）あとの同梱物に旧書式は 1 件も残っていないので、**台帳が古い
        綴りを持ったまま**の状況を作って規則そのものを固定する（親子の両方に効くこと）。
        """
        # 別名表を足す**前**の refresh を再現する（当時の表では `GPL3` が寄らなかった）。
        monkeypatch.setattr(gen_sbom, "_LICENSE_ALIASES", {})
        stale = gen_sbom.build_portable_git_inventory(
            archive_sha256="0" * 64,
            asset_url="https://example/PortableGit-2.55.0.3-64-bit.7z.exe",
            fetched="2026-09-15",
            **PORTABLE_GIT_FIXTURE,
        )
        coreutils = next(pkg for pkg in stale["packages"] if pkg["name"] == "coreutils")
        assert (coreutils["licenses"], coreutils["license_names"]) == ([], ["GPL3"])

        monkeypatch.undo()  # `GPL3` を別名表に足した「いま」の生成へ戻す
        monkeypatch.setattr(gen_sbom, "_load_portable_git_inventory", lambda *a, **k: {"PortableGit@2.55.0.3": stale})
        component = {"name": "PortableGit", "version": "2.55.0.3", "properties": []}
        children, unresolved = gen_sbom._portable_git_bundle(component)
        assert unresolved == []
        child = next(c for c in children if c["name"] == "coreutils")
        assert gen_sbom.component_licenses(child) == ["GPL-3.0-or-later"]
        assert gen_sbom.component_licenses(component) == ["GPL-3.0-or-later"]
        assert "GPL3" not in (_prop(component, "doggies:license-names") or "")

    def test_aliases_do_not_move_the_copyleft_gate(self, gen_sbom, sbom):
        """別名の追加で GPL 義務の集合が動かない（#2160 AC-5）。 # [LOGIC]

        ``Artistic-1.0-Perl`` は copyleft ではないが、``PerlArtistic`` を申告する perl-*
        の多くは ``GPL`` も併記している。**寄せたことで GPL 義務が消えて見える**ような
        事故が起きていないことを、認知台帳の全数一致で確かめる。
        """
        assert _unscanned_required(gen_sbom, sbom) == []
        assert sorted(_forced_gpl(gen_sbom, sbom)) == sorted(ACKNOWLEDGED_GPL_OBLIGATIONS)

    def test_pypi_license_reads_installed_metadata(self, gen_sbom):
        """install 済み dist から license を引く（PEP 639 の License-Expression 優先）。 # [LOGIC]

        **これは ``--refresh-licenses``（人の作業）専用の読み取り器である。** 生成経路が
        ここを呼ぶと SBOM が実行環境で変わる（#2127）。呼んでいないことは
        ``TestLicensesDoNotDependOnTheHost`` が検査する。
        """
        assert gen_sbom._pypi_license("click")
        assert gen_sbom._pypi_license("no-such-package-xyzzy") is None


class TestLicensesDoNotDependOnTheHost:
    """**SBOM は lockfile と pin の正本だけから決まり、どの環境でも同一になる**（#2127）。

    実測（main = ``e9477d85``）では interpreter を変えるだけで pypi の被覆が 79/82 と
    62/82 に振れ、``HOME`` を空にすると cargo が 542/543 から 0/543 まで落ちた。
    version と hash は正本から読んでいるのに license だけホストを見ていた、という
    不整合を塞いだことの回帰ガード。
    """

    def test_generation_never_touches_the_host_readers(self, gen_sbom, monkeypatch):
        """生成経路が ``_pypi_license`` / ``_cargo_license`` を**1 度も呼ばない**。 # [LOGIC]

        「ホストを見ていない」を最も直接に言い切れる形にする。被覆率の数値比較では
        「たまたま同じだった」と区別できない。
        """

        def forbidden(*args, **kwargs):
            raise AssertionError("生成経路がビルドホストを読んだ（#2127 の回帰）")

        monkeypatch.setattr(gen_sbom, "_pypi_license", forbidden)
        monkeypatch.setattr(gen_sbom, "_cargo_license", forbidden)
        bom = gen_sbom.build_sbom(build_kind="slim")
        assert bom["components"]

    def test_output_is_identical_with_an_empty_home(self, gen_sbom, monkeypatch, tmp_path):
        """``HOME`` を空にしても ``components`` と識別情報が完全一致する。 # [LOGIC]

        cargo の取得元は ``~/.cargo/registry`` だったので、これが本件の直接の受益検証。
        ``serialNumber`` と ``metadata`` の識別情報（#2160）もホストを見ないことを同じ
        検査で固定する —— 時刻（``timestamp``）だけは実行ごとに動くので比較から外す。
        """

        baseline = _sbom_identity(gen_sbom.build_sbom(build_kind="slim"))
        monkeypatch.setattr(gen_sbom.Path, "home", classmethod(lambda cls: tmp_path))
        assert _sbom_identity(gen_sbom.build_sbom(build_kind="slim")) == baseline

    def test_licenses_come_from_the_ledger(self, gen_sbom, monkeypatch):
        """台帳を空にすると pypi / cargo が ``unknown`` になる（= 台帳が唯一の出所）。 # [LOGIC]"""
        monkeypatch.setattr(gen_sbom, "_load_license_ledger", lambda *a, **k: {})
        bom = gen_sbom.build_sbom(build_kind="slim")
        for eco in ("pypi", "cargo"):
            components = _by_eco(bom, eco)
            assert components
            assert all(gen_sbom.has_unknown_license(c) for c in components), eco
        # npm は lockfile から読むので台帳と無関係（巻き込み事故の検査）。
        assert not any(gen_sbom.has_unknown_license(c) for c in _by_eco(bom, "npm"))

    def test_ledger_is_keyed_by_name_and_version(self, gen_sbom, monkeypatch):
        """版が動いたら台帳が外れて ``unknown`` に落ちる（**古い値を出し続けない**）。 # [LOGIC]

        「手で書いた在庫表は腐る」（#2061）への構造的対処。腐敗を隠さず検知可能にする。
        """
        ledger = gen_sbom._load_license_ledger()
        shifted = {
            eco: {f"{key.rsplit('@', 1)[0]}@0.0.0-not-a-real-version": value for key, value in entries.items()}
            for eco, entries in ledger.items()
        }
        monkeypatch.setattr(gen_sbom, "_load_license_ledger", lambda *a, **k: shifted)
        pypi = _by_eco(gen_sbom.build_sbom(build_kind="slim"), "pypi")
        assert pypi
        assert all(gen_sbom.has_unknown_license(c) for c in pypi)

    def test_unreadable_license_is_unknown_not_absent(self, gen_sbom, monkeypatch):
        """読めない license は ``licenses`` キーごと消えず ``unknown`` として出る。 # [LOGIC]

        キーごと消すと「license が無い」と「license を読めなかった」が同じ表現になり、
        検査が後者を前者と同一視して fail-open する（#2128 の直接原因）。
        """
        monkeypatch.setattr(gen_sbom, "_load_license_ledger", lambda *a, **k: {})
        for component in _by_eco(gen_sbom.build_sbom(build_kind="slim"), "pypi"):
            # `id` ではなく `name` に置く —— CycloneDX の `license.id` は SPDX の id 一覧
            # しか受け取らず、`LicenseRef-` は schema 検証で弾かれる（#2160）。
            assert component["licenses"] == [{"license": {"name": gen_sbom.UNKNOWN_LICENSE}}], component["name"]

    def test_ledger_covers_every_third_party_component(self, gen_sbom, sbom):
        """pypi と registry 由来の cargo crate に ``unknown`` が 1 件も無い。 # [LOGIC]

        ``Cargo.lock`` の workspace member（``checksum`` を持たない自社 crate）は
        third-party の license を言い直す対象ではないので除く。
        """
        gaps = [c["name"] for c in _by_eco(sbom, "pypi") if gen_sbom.has_unknown_license(c)]
        gaps += [
            c["name"]
            for c in _by_eco(sbom, "cargo")
            if _prop(c, "doggies:cargo-source") == "registry" and gen_sbom.has_unknown_license(c)
        ]
        assert gaps == [], f"台帳に無い third-party component がある（--refresh-licenses が要る）: {gaps}"

    def test_own_crate_does_not_restate_a_third_party_license(self, gen_sbom, sbom):
        """**自社 crate は ``licenses`` キーを出さない**（#2160 の意思決定 4）。 # [LOGIC]

        ``Cargo.lock`` の workspace member（``checksum`` を持たない）は own-build と同じ
        主体（doggies 自身）である。``unknown`` を出すと「読めなかった」と同じ表現になり、
        埋める先の無い穴を穴と呼び続けることになる。doggies 自身の配布条件を決める判断は
        SBOM の外（#2160 の非目標）。
        """
        workspace = [c for c in _by_eco(sbom, "cargo") if _prop(c, "doggies:cargo-source") == "workspace"]
        # 同梱 rhodopsin の wrapper（#2900）も自社 crate。
        assert [c["name"] for c in workspace] == ["doggies-desktop", "doggies-rhodopsin"]
        for component in workspace:
            assert "licenses" not in component, "自社 crate が第三者 license を言い直している"
            assert "自社 crate" in (_prop(component, "doggies:license-source") or "")
        # registry 由来はこれまで通り licenses を出す（巻き込み事故の検査）。
        registry = [c for c in _by_eco(sbom, "cargo") if _prop(c, "doggies:cargo-source") == "registry"]
        assert registry and all(c.get("licenses") for c in registry)

    def test_git_pinned_rhodopsin_names_its_revision(self, gen_sbom, sbom):
        """git の固定 rev の rhodopsin は ``git`` と名乗り、rev を vcs 参照で持つ（#2900）。 # [LOGIC] AC-8

        ``checksum`` を持たないので、区別しないと自社 crate（workspace）扱いで license を出さなくなる。
        上流は第三者ではないが別 repo の成果物なので、license（MIT）と rev を SBOM から読めるようにする。
        """
        git = {c["name"]: c for c in _by_eco(sbom, "cargo") if _prop(c, "doggies:cargo-source") == "git"}
        assert set(git) == {"rhodopsin"}
        for component in git.values():
            assert gen_sbom.has_unknown_license(component) is False
            assert _prop(component, "doggies:lockfile") == "rust/doggies-rhodopsin/Cargo.lock"
            (ref,) = component["externalReferences"]
            assert ref["type"] == "vcs"
            assert ref["url"].startswith("git+https://github.com/stellar-aiz/rhodopsin?rev=")
        assert not gen_sbom.license_exemption(git["rhodopsin"]), "git 依存を自社 crate として免除している"

    def test_rhodopsin_adds_no_copyleft(self, gen_sbom, sbom):
        """rhodopsin の wrapper が持ち込む crate に copyleft が無い（#2900 AC-8。憲章 3）。 # [LOGIC]"""
        only_rhodopsin = [
            c for c in _by_eco(sbom, "cargo") if _prop(c, "doggies:lockfile") == "rust/doggies-rhodopsin/Cargo.lock"
        ]
        assert only_rhodopsin, "rust/doggies-rhodopsin/Cargo.lock の crate が SBOM に無い"
        copyleft = [
            c["name"]
            for c in only_rhodopsin
            if any(x in json.dumps(c.get("licenses", [])) for x in ("GPL", "MPL", "EPL", "CDDL"))
        ]
        assert copyleft == []

    def test_no_unresolved_license_remains(self, gen_sbom, sbom):
        """``doggies:unresolved`` に license の穴が残らない（#2160 AC-7）。 # [LOGIC]

        実測（main = ``e5f6cf4b``）では「license 未解決 1 件（doggies-desktop@0.12.0）」
        が出ていた。唯一の穴が自社 crate だったので、言い直しをやめれば穴が消える。
        """
        assert gen_sbom._license_gaps(sbom["components"]) == []
        assert _prop(sbom["metadata"], "doggies:unresolved") == "なし"

    def test_license_source_is_disclosed(self, sbom):
        """``licenses`` を出す component は出所も出す（値と信頼の質を分けて読ませる）。 # [LOGIC]"""
        for component in sbom["components"]:
            if component.get("licenses"):
                assert _prop(component, "doggies:license-source"), component["name"]

    def test_license_gap_surfaces_in_unresolved(self, gen_sbom, monkeypatch):
        """台帳が読めないとき、それが ``unresolved`` に名前で出る。 # [LOGIC]

        AGENTS.md 原則 5（落としたものは名前で残す）。件数だけでは直し方が分からない。
        """
        monkeypatch.setattr(gen_sbom, "_load_license_ledger", lambda *a, **k: {})
        bom = gen_sbom.build_sbom(build_kind="slim")
        unresolved = _prop(bom["metadata"], "doggies:unresolved") or ""
        assert "license 未解決" in unresolved
        assert "--refresh-licenses" in unresolved
        assert "読めない" in (_prop(bom["metadata"], "doggies:license-ledger") or "")


class TestLicenseLedgerRefresh:
    """台帳の更新は**人の作業**で、生成とは別経路（#2127 の D1）。

    ⚠️ ``tests/conftest.py`` が ``$HOME`` を tmp へ隔離している（#1479）ので、**test の中では
    cargo registry が常に空**である。ここが本 Issue の実害の裏返しで、旧実装の cargo license
    被覆は pytest の中では常に 0/543 だった（= copyleft ゲートは cargo を 1 件も見ていなかった）。
    だから cargo 側は読み取り器を差し替えて機構だけを検査する。
    """

    def test_refresh_writes_a_ledger_the_generator_can_read(self, gen_sbom, tmp_path):
        """``--refresh-licenses`` が生成経路の読める形の台帳を書く。 # [LOGIC]"""
        target = tmp_path / "ledger.json"
        summary, _ = gen_sbom.refresh_license_ledger(target)
        assert summary["pypi"], "ホストの interpreter から 1 件も読めていない"
        written = gen_sbom._load_license_ledger(target)
        assert set(written) == {"pypi", "cargo"}, "$comment が ecosystem として読まれている"
        assert all("license" in entry and "source" in entry for entry in written["pypi"].values())

    def test_refresh_records_cargo_with_its_source(self, gen_sbom, tmp_path, monkeypatch):
        """cargo は ``Cargo.lock`` の全 package を鍵にし、出所を記録する。 # [LOGIC]"""
        monkeypatch.setattr(gen_sbom, "_cargo_license", lambda name, version: "MIT")
        # git の固定 rev で依存した crate（#2900 の rhodopsin）は checkout から読む。
        monkeypatch.setattr(gen_sbom, "_cargo_git_license", lambda name, version, source: "MIT")
        target = tmp_path / "ledger.json"
        summary, _ = gen_sbom.refresh_license_ledger(target)
        packages = gen_sbom._cargo_locked_packages()
        assert summary["cargo"] == len(packages)
        entries = gen_sbom._load_license_ledger(target)["cargo"]
        git = {f"{p['name']}@{p['version']}" for p in packages if gen_sbom._cargo_source_kind(p) == "git"}
        assert git, "git 依存の crate が lockfile に無い"
        for key, entry in entries.items():
            expected = gen_sbom.LICENSE_SOURCE_CARGO_GIT if key in git else gen_sbom.LICENSE_SOURCE_CARGO_REGISTRY
            assert entry["source"] == expected, key

    def test_refresh_keeps_values_this_host_cannot_read(self, gen_sbom, tmp_path, monkeypatch):
        """**merge であって上書きではない。** 読めなかった既存値を消さない。 # [LOGIC]

        ``pywin32`` / ``colorama`` / ``tzdata`` は macOS に install されないので、
        上書きにすると macOS で refresh するたび Windows 由来の値が消える。
        """
        key = next(k for k in gen_sbom._shipped_python_packages()[0] if k.startswith("pywin32@"))
        target = tmp_path / "ledger.json"
        target.write_text(
            json.dumps({"pypi": {key: {"license": "Planted-1.0", "source": "test"}}, "cargo": {}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(gen_sbom, "_pypi_license", lambda name: None)  # どのホストでも読めない状況
        summary, _ = gen_sbom.refresh_license_ledger(target)
        assert gen_sbom._load_license_ledger(target)["pypi"][key] == {"license": "Planted-1.0", "source": "test"}
        assert summary["pypi_kept"] == 1

    def test_refresh_keeps_what_a_human_verified_against_the_primary_source(self, gen_sbom, tmp_path, monkeypatch):
        """**``pypi-json`` の値を ``importlib.metadata`` の自由文で上書きしない**（#2160）。 # [LOGIC]

        ``reportlab`` / ``python-dateutil`` は metadata では自由文しか名乗らないのに、
        この host に install 済みなので「読めなかったから残る」経路には乗らない。出所の
        質が違う（人が LICENSE 本文を読んだ値 vs 機械が拾った表示名）ものを、質の低い方で
        潰さないことを構造で固定する。
        """
        key = next(k for k in gen_sbom._shipped_python_packages()[0] if k.startswith("reportlab@"))
        target = tmp_path / "ledger.json"
        target.write_text(
            json.dumps(
                {"pypi": {key: {"license": "BSD-3-Clause", "source": gen_sbom.LICENSE_SOURCE_PYPI_JSON}}, "cargo": {}}
            ),
            encoding="utf-8",
        )
        # host は読める（= 自由文を返す）状況。上書きの誘惑が最大になる条件で検査する。
        free_text = "BSD license (see license.txt for details), Copyright (c) 2000-2025, ReportLab Inc."
        monkeypatch.setattr(gen_sbom, "_pypi_license", lambda name: free_text if name == "reportlab" else None)
        summary, _ = gen_sbom.refresh_license_ledger(target)
        assert gen_sbom._load_license_ledger(target)["pypi"][key] == {
            "license": "BSD-3-Clause",
            "source": gen_sbom.LICENSE_SOURCE_PYPI_JSON,
        }
        assert summary["pypi_kept"] >= 1

    def test_the_ledger_states_the_two_verified_licenses(self, gen_sbom):
        """台帳の実物に、人が一次資料で確認した 2 件が ``pypi-json`` で入っている。 # [LOGIC]

        根拠は #2160 の 現象 の表（``reportlab`` の sdist の ``LICENSE`` は 3 条項 BSD、
        ``python-dateutil`` の ``LICENSE`` は 2017-12-01 以降 Apache-2.0 / それ以前
        BSD-3-Clause の二層）。
        """
        pypi = gen_sbom._load_license_ledger()["pypi"]
        assert pypi["reportlab@5.0.0"] == {"license": "BSD-3-Clause", "source": gen_sbom.LICENSE_SOURCE_PYPI_JSON}
        assert pypi["python-dateutil@2.9.0.post0"] == {
            "license": "Apache-2.0 AND BSD-3-Clause",
            "source": gen_sbom.LICENSE_SOURCE_PYPI_JSON,
        }

    def test_refresh_prunes_entries_no_lockfile_mentions(self, gen_sbom, tmp_path):
        """lockfile に無い鍵は落とす（死んだ項目で台帳が膨らみ続けない）。 # [LOGIC]"""
        target = tmp_path / "ledger.json"
        target.write_text(
            json.dumps({"pypi": {"ghost-package@9.9.9": {"license": "MIT", "source": "test"}}, "cargo": {}}),
            encoding="utf-8",
        )
        summary, _ = gen_sbom.refresh_license_ledger(target)
        assert "ghost-package@9.9.9" not in gen_sbom._load_license_ledger(target)["pypi"]
        assert summary["pypi_pruned"] == 1

    def test_refresh_names_the_holes_it_could_not_fill(self, gen_sbom, tmp_path, monkeypatch):
        """埋まらなかった穴を**名前で**返す（件数だけでは直すホストが分からない）。 # [LOGIC]"""
        monkeypatch.setattr(gen_sbom, "_pypi_license", lambda name: None)
        monkeypatch.setattr(gen_sbom, "_cargo_license", lambda name, version: None)
        _, gaps = gen_sbom.refresh_license_ledger(tmp_path / "ledger.json")
        assert gaps
        assert all(gap.startswith(("pypi:", "cargo:")) for gap in gaps)


#: 公式 ``SKILL.md`` の ``## Dependencies`` 節と同じ形の本文。実測の綴り（``·`` 区切り、括弧に
#: 導入方法、コード片とスクリプトパスの backtick）をそのまま写している。**抽出器の検査に上流の
#: 実物も plugin の install 状態も要らない**ようにするための fixture（#2189）。
_SKILL_MD_FIXTURE = """# pptx

## Dependencies

`pptxgenjs` (npm) · `markitdown[pptx]`, `Pillow` (pip) · LibreOffice (`soffice`) · `pdftoppm` (Poppler)

## Usage

Call `require('pptxgenjs')` and run `scripts/office/soffice.py`.
"""


class TestPortableGitBundleListIsSingleSource:
    """**CI の展開と SBOM 台帳が同じ同梱リストを読む**（#2129 の修正提案 1）。

    ここが 2 か所に分かれていると、CI が配る集合と SBOM が申告する集合が静かにズレる
    ——「配っているのに申告に無い」がまさに本 Issue の症状だった。#2161 が同梱範囲を
    閉包へ絞るときも、リストを書き換えるだけで両方が揃って縮む形にしておく。
    """

    #: 7z 展開ステップを持つ workflow。両方が同じリストを読んでいることを確かめる。
    WORKFLOWS = (
        ".github/workflows/desktop-release.yml",
        ".github/workflows/desktop-sidecar-ci.yml",
    )

    def test_ac1_workflows_and_gen_sbom_read_the_same_list(self, gen_sbom):
        """AC-1: workflow YAML と ``gen_sbom.py`` の参照パスが一致する。 # [LOGIC]"""
        expected = gen_sbom.PORTABLE_GIT_BUNDLE_LIST.relative_to(REPO_ROOT).as_posix()
        assert (REPO_ROOT / expected).is_file(), expected
        for workflow in self.WORKFLOWS:
            text = (REPO_ROOT / workflow).read_text(encoding="utf-8")
            # pwsh は Windows のパス区切りで書く。どちらの綴りでも「同じファイル」を指す。
            assert expected.replace("/", "\\") in text or expected in text, (
                f"{workflow} が {expected} を読んでいない（同梱集合の定義が 2 か所に分かれている）"
            )

    def test_ac1_workflows_do_not_hardcode_the_set(self):
        """AC-1: 7z の引数に集合を直書きしない（リストが唯一の正本）。 # [LOGIC]"""
        for workflow in self.WORKFLOWS:
            text = (REPO_ROOT / workflow).read_text(encoding="utf-8")
            assert "-x!etc" not in text, f"{workflow} に除外がハードコードされている"
            assert "-i@pg-include.txt" in text and "-x@pg-exclude.txt" in text, workflow

    def test_ac1_list_parses_into_include_and_exclude(self, gen_sbom):
        """AC-1: 行頭 ``!`` が exclude、``#`` と空行は無視。 # [LOGIC]"""
        include, exclude = gen_sbom.read_portable_git_bundle_list()
        assert exclude == ["etc/gitconfig", "etc/gitattributes", "etc/ssh", "etc/pki", "etc/pkcs11"]
        assert not any(entry.startswith(("#", "!")) for entry in include + exclude)
        assert all(entry and not entry.startswith("/") and "\\" not in entry for entry in include + exclude)

    def test_ac1_list_is_the_bash_tool_closure(self, gen_sbom):
        """#2161: include は閉包の粒度で、``usr`` / ``etc`` を丸ごと取らない。 # [LOGIC]

        ここが緩むと 116 パッケージ・194MB へ静かに戻る（#2161 の起点）。**起点である
        ``usr/bin/bash.exe`` が在ること**と、**丸ごと include が無いこと**の両方を固定する。
        """
        include, _ = gen_sbom.read_portable_git_bundle_list()
        assert "usr/bin/bash.exe" in include, "Bash tool の起点が同梱リストから消えている"
        assert not {"usr", "etc", "usr/bin"} & set(include), "閉包ではなく丸ごと同梱に戻っている"

    def test_ac1_sidecar_ci_runs_when_the_list_changes(self):
        """AC-1: リストだけを変える PR でも Windows レッグが回る（#2161 の検証経路）。 # [LOGIC]"""
        text = (REPO_ROOT / ".github/workflows/desktop-sidecar-ci.yml").read_text(encoding="utf-8")
        head = text.split("jobs:", 1)[0]
        assert "scripts/portable-git-bundle.txt" in head, "pull_request の paths にリストが無い"

    def test_ac8_sidecar_ci_compares_the_extraction_with_the_inventory(self, gen_sbom):
        """AC-8: Windows レッグが展開結果と台帳の件数を突き合わせる。 # [LOGIC]

        台帳は macOS で作る。**Windows で実際に展開した結果と一致すること**を確かめるのは
        sidecar CI だけなので、そのステップが在ることを検査で固定する（実行結果の確認は
        CI の run に委ねる）。
        """
        text = (REPO_ROOT / ".github/workflows/desktop-sidecar-ci.yml").read_text(encoding="utf-8")
        inventory = gen_sbom.PORTABLE_GIT_INVENTORY.relative_to(REPO_ROOT).as_posix().replace("/", "\\")
        assert inventory in text, "sidecar CI が台帳を読んでいない"
        assert "shipped_files" in text and "throw" in text, "件数の不一致で落ちない"


#: ``7z l -ba`` の出力・``etc/package-versions.txt``・pacman DB を最小限で再現した fixture。
#: **実物（9,580 行 / 800 パッケージ）を commit せずに突き合わせの規則を固定する**ための素材で、
#: 実測値そのものの検査は commit 済みの台帳に対して行う（``TestPortableGitInventoryLedger``）。
PORTABLE_GIT_FIXTURE = {
    "listing": "\n".join(
        [
            "2026-07-11 00:26:24 D....            0            0  usr",
            "2026-07-11 00:25:21 ....A          100     14799646  usr/bin/bash.exe",
            "2026-07-11 00:25:21 ....A           10               usr/bin/msys-2.0.dll",
            "2026-07-11 00:25:21 ....A            7               usr/bin/vi",
            "2026-07-11 00:25:21 ....A            5               usr/share/licenses/mintty/LICENSE.GPL",
            "2026-07-11 00:25:21 ....A            3               usr/bin/mintty.exe",
            "2026-07-11 00:25:21 ....A            1               etc/gitconfig",
            "2026-07-11 00:25:21 ....A            1               etc/ssh/ssh_config",
            "2026-07-11 00:25:21 ....A            9               mingw64/bin/curl.exe",
        ]
    ),
    # `mingw-w64-` 接頭辞付き（mingw64/ 側）は同梱していないので候補にしない。
    "package_versions": (
        "bash 5.3.015-1\ncoreutils 8.32-5\nmintty 3.7.8-1\nlibdb 6.2.32-6\nmingw-w64-x86_64-curl 8.22.0-1\n"
    ),
    "desc_by_dir": {
        "bash-5.3.015-1": "%NAME%\nbash\n\n%LICENSE%\nspdx:GPL-3.0-or-later\n\n%URL%\nhttps://example\n",
        # 旧書式（別名表で寄せる）
        "coreutils-8.32-5": "%NAME%\ncoreutils\n\n%LICENSE%\nGPL3\n",
        # 自由文（推測せず license.name へ逃がす）+ msys.db の方が新しい（版ズレ）
        "mintty-3.7.9-1": "%NAME%\nmintty\n\n%LICENSE%\ncustom\nGPL\n",
        "libdb-6.2.32-6": "%NAME%\nlibdb\n\n%LICENSE%\nspdx:AGPL-3.0-or-later\n",
    },
    "files_by_dir": {
        "bash-5.3.015-1": "%FILES%\nusr/\nusr/bin/\nusr/bin/bash.exe\nusr/bin/bashbug\n",
        "coreutils-8.32-5": "%FILES%\nusr/bin/msys-2.0.dll\n",
        "mintty-3.7.9-1": "%FILES%\nusr/bin/mintty.exe\nusr/share/licenses/mintty/LICENSE.GPL\n",
        # 一覧に在るが実体を同梱していない（AGPL-3.0-or-later。落ちることを固定する）
        "libdb-6.2.32-6": "%FILES%\nusr/bin/msys-db-6.2.dll\n",
    },
    # **fixture は自前の同梱リストを持つ。** ここで実物（scripts/portable-git-bundle.txt）を
    # 読むと、同梱範囲を絞る（#2161）たびに「include / exclude の規則」の検査が道連れで落ちる。
    # 検査したいのは規則であって出荷集合ではないので、粗いリスト（ディレクトリ 1 語 + 除外）を
    # 渡して規則の両側（再帰 include と exclude）を踏ませる。実測値は台帳側で見る。
    "bundle": (
        ["usr", "etc", "LICENSE.txt"],
        ["etc/gitconfig", "etc/gitattributes", "etc/ssh", "etc/pki", "etc/pkcs11"],
    ),
}


@pytest.fixture(scope="module")
def portable_git_inventory(gen_sbom):
    """fixture から組んだ inventory（**ネットワークも 7z も使わない**）。"""
    return gen_sbom.build_portable_git_inventory(
        archive_sha256="0" * 64,
        asset_url="https://example/PortableGit-2.55.0.3-64-bit.7z.exe",
        fetched="2026-09-15",
        **PORTABLE_GIT_FIXTURE,
    )


class TestPortableGitInventoryIsBuiltFromTheDb:
    """**同梱の実体を機械で突き合わせる**（#2129 の修正提案 2）。"""

    def test_ac2_only_bundled_files_count(self, portable_git_inventory):
        """AC-2: 同梱リストの include / exclude が出荷集合を決める。 # [LOGIC]"""
        assert portable_git_inventory["shipped_files"] == 5  # mingw64/ と etc/gitconfig・etc/ssh を除く
        assert portable_git_inventory["shipped_bytes"] == 125

    def test_ac2_packages_come_from_package_versions(self, portable_git_inventory):
        """AC-2: ``mingw-w64-`` 接頭辞（mingw64/ 側）は候補にしない。 # [LOGIC]"""
        names = [pkg["name"] for pkg in portable_git_inventory["packages"]]
        assert names == ["bash", "coreutils", "mintty"]
        assert not [name for name in names if name.startswith("mingw-w64-")]

    def test_ac2_new_and_old_license_spellings_reach_spdx(self, portable_git_inventory):
        """AC-2: ``spdx:`` 新書式と ``GPL3`` 旧書式がどちらも SPDX に寄る。 # [LOGIC]"""
        by_name = {pkg["name"]: pkg for pkg in portable_git_inventory["packages"]}
        assert by_name["bash"]["licenses"] == ["GPL-3.0-or-later"]
        assert by_name["coreutils"]["licenses"] == ["GPL-3.0-or-later"]

    def test_ac2_ambiguous_spellings_are_not_guessed(self, portable_git_inventory):
        """AC-2: ``custom`` / ``GPL`` 単独は SPDX に寄せず ``license_names`` へ。 # [LOGIC]

        字形だけで判定すると ``GPL`` は ``^[A-Za-z0-9.+:-]+$`` を素通りして**存在しない
        SPDX id** になる（``PSF`` と同じ罠）。推測しないことを構造で固定する。
        """
        mintty = next(p for p in portable_git_inventory["packages"] if p["name"] == "mintty")
        assert mintty["licenses"] == []
        assert mintty["license_names"] == ["custom", "GPL"]

    def test_ac2_version_skew_is_recorded_not_hidden(self, portable_git_inventory):
        """AC-2: ``msys.db`` と同梱の版がズレたら ``license_source`` に残す。 # [LOGIC]"""
        mintty = next(p for p in portable_git_inventory["packages"] if p["name"] == "mintty")
        assert "版ズレ" in mintty["license_source"] and "3.7.9-1" in mintty["license_source"]

    def test_ac2_listed_but_not_shipped_is_dropped_with_a_reason(self, portable_git_inventory):
        """AC-2: ``libdb``（一覧に在るが実体なし）は理由つきで落ちる。 # [LOGIC]

        一覧は実体より広い。**ファイル一覧が真**なので、出荷ファイルを持たないものを
        「配っている」と申告しない —— ただし消すのではなく理由を残す。
        """
        assert "libdb" not in {pkg["name"] for pkg in portable_git_inventory["packages"]}
        dropped = {entry["name"]: entry["reason"] for entry in portable_git_inventory["dropped"]}
        assert "libdb" in dropped and "実体が無い" in dropped["libdb"]

    def test_ac2_unmapped_files_are_named(self, portable_git_inventory):
        """AC-2: file → package を引けなかった出荷ファイルを名前で残す。 # [LOGIC]"""
        assert portable_git_inventory["unresolved_files"] == ["usr/bin/vi"]

    def test_ac2_file_counts_close(self, portable_git_inventory):
        """AC-2: パッケージの files 合計 ＋ unresolved ＝ 出荷ファイル数。 # [LOGIC]

        この等式が成り立つから CI の展開結果と突き合わせられる（AC-8）。
        """
        counted = sum(pkg["files"] for pkg in portable_git_inventory["packages"])
        assert counted + len(portable_git_inventory["unresolved_files"]) == portable_git_inventory["shipped_files"]

    def test_ac2_license_text_presence_is_recorded(self, portable_git_inventory):
        """AC-2: ``usr/share/licenses/<pkg>/`` の有無を残す（#2096 の入力）。 # [LOGIC]"""
        by_name = {pkg["name"]: pkg for pkg in portable_git_inventory["packages"]}
        assert by_name["mintty"]["has_license_text"] is True
        assert by_name["bash"]["has_license_text"] is False


class TestPortableGitInventoryLedger:
    """commit 済みの台帳そのもの（``--refresh-portable-git`` の実出力）。"""

    @pytest.fixture(scope="class")
    def entry(self, gen_sbom):
        inventory = gen_sbom._load_portable_git_inventory()
        version = gen_sbom._resolve_pin(next(s for s in gen_sbom.NON_LOCKFILE_PINS if s["name"] == "PortableGit"))
        key = f"PortableGit@{version}"
        assert key in inventory, f"{key} が台帳に無い（pin を上げたら --refresh-portable-git が要る）"
        return inventory[key]

    def test_ac3_archive_is_the_pinned_one(self, entry):
        """AC-3: 台帳の sha256 が pin した配布物のもの。 # [LOGIC]"""
        assert entry["archive_sha256"] == "ab00566336b5472120f9a52d34f2e79c5406535792acb0548001ffd0bd090e5d"
        assert entry["asset_url"].endswith("PortableGit-2.55.0.3-64-bit.7z.exe")
        assert entry["bundle_list"] == "scripts/portable-git-bundle.txt"

    def test_ac3_measured_shape(self, entry):
        """AC-3: 実測（2026-09-15）の形。 # [LOGIC]

        件数を固定するのは**同梱範囲が黙って動かない**ようにするため。同梱リストを書き換えたら
        ここが落ちるので、台帳と一緒に期待値を更新することになる（#2161 で 113 件 / 4,986
        ファイル / 194MB から Bash tool の閉包へ絞った）。
        """
        assert len(entry["packages"]) == 17
        assert entry["shipped_files"] == 576
        assert entry["shipped_bytes"] == 26275293
        assert entry["unresolved_files"] == ["LICENSE.txt"]
        counted = sum(pkg["files"] for pkg in entry["packages"])
        assert counted + len(entry["unresolved_files"]) == entry["shipped_files"]

    def test_ac3_libdb_is_not_claimed_as_shipped(self, entry):
        """AC-3: ``libdb``（AGPL-3.0-or-later）は落ちている。 # [LOGIC]"""
        assert "libdb" not in {pkg["name"] for pkg in entry["packages"]}
        assert "libdb" in {drop["name"] for drop in entry["dropped"]}

    def test_ac3_bash_is_gpl3(self, entry):
        """AC-3: Bash tool の実行基盤である bash が GPL-3.0-or-later。 # [LOGIC]"""
        bash = next(pkg for pkg in entry["packages"] if pkg["name"] == "bash")
        assert bash["licenses"] == ["GPL-3.0-or-later"]

    def test_ac3_every_package_states_a_license(self, entry):
        """AC-3: 全パッケージが SPDX か自由文のどちらかで license を持つ。 # [LOGIC]"""
        silent = [pkg["name"] for pkg in entry["packages"] if not pkg["licenses"] and not pkg["license_names"]]
        assert silent == [], f"license が読めていない: {silent}"


class TestPortableGitIsExplodedIntoComponents:
    """**同梱の実体が 1 件ではなく 17 件として見える**（#2129 の修正提案 3 / #2161）。"""

    def test_ac4_every_bundled_package_is_top_level(self, sbom):
        """AC-4: MSYS2 パッケージが top-level の component として出る。 # [LOGIC]

        nested ``components`` にすると copyleft ゲート（``_unscanned_required``）が
        top-level しか走査しないので 17 件がまるごと検査の外へ落ちる（#2128 の再発）。
        """
        msys2 = _by_eco(sbom, "msys2")
        assert len(msys2) == 17
        for component in msys2:
            assert component["scope"] == "required"
            assert _prop(component, "doggies:bundled-by") == "PortableGit"
        assert not [c for c in sbom["components"] if c.get("components")], "nested components を作らない"

    def test_ac4_every_bundled_package_states_a_license(self, gen_sbom, sbom):
        """AC-4: 同梱の全件が license を持つ（``unknown`` が無い）。 # [LOGIC]"""
        unknown = [c["name"] for c in _by_eco(sbom, "msys2") if gen_sbom.has_unknown_license(c)]
        assert unknown == [], unknown

    def test_ac4_portable_git_carries_the_and_expression(self, gen_sbom, sbom):
        """AC-4: ``PortableGit`` が子の ``AND`` 式を持つ（``unknown`` ではない）。 # [LOGIC]"""
        portable_git = next(c for c in sbom["components"] if c["name"] == "PortableGit")
        assert not gen_sbom.has_unknown_license(portable_git)
        expression = portable_git["licenses"][0]["expression"]
        assert " AND " in expression and "GPL-3.0-or-later" in expression

    def test_ac4_dependencies_link_portable_git_to_its_packages(self, sbom):
        """AC-4: ``dependencies`` で ``PortableGit`` → 各パッケージの辺が張られる。 # [LOGIC]"""
        portable_git = next(c for c in sbom["components"] if c["name"] == "PortableGit")
        edge = next(d for d in sbom["dependencies"] if d["ref"] == portable_git["bom-ref"])
        assert len(edge["dependsOn"]) == len(_by_eco(sbom, "msys2"))
        assert set(edge["dependsOn"]) == {c["bom-ref"] for c in _by_eco(sbom, "msys2")}

    def test_ac4_bom_refs_are_unique(self, sbom):
        """AC-4: ``bom-ref`` が重複しない（``which`` 等は npm にも同名が居る）。 # [LOGIC]"""
        refs = [c["bom-ref"] for c in sbom["components"] if c.get("bom-ref")]
        assert len(refs) == len(set(refs))

    def test_ac4_a_stale_inventory_key_falls_to_unresolved(self, gen_sbom, monkeypatch):
        """AC-4: 台帳の鍵が外れたら ``PortableGit`` と子が ``unresolved`` に落ちる。 # [LOGIC]

        版を上げて refresh を忘れたら**黙って古い一覧を出し続けない**（#2127 と同じ構造）。
        落ちた先は license 不明なので copyleft ゲートも同時に赤くなる（fail-closed）。
        """
        monkeypatch.setattr(gen_sbom, "_load_portable_git_inventory", lambda *a, **k: {})
        stale = gen_sbom.build_sbom(build_kind="slim")

        assert _by_eco(stale, "msys2") == []
        portable_git = next(c for c in stale["components"] if c["name"] == "PortableGit")
        assert gen_sbom.has_unknown_license(portable_git)
        unresolved = _prop(stale["metadata"], "doggies:unresolved") or ""
        assert "--refresh-portable-git" in unresolved
        assert "PortableGit" in _unscanned_required(gen_sbom, stale)

    def test_ac7_license_text_mismatch_is_stated(self, sbom):
        """AC-7: 同梱 ``LICENSE.txt`` が実体と一致しないことが property に出る。 # [LOGIC]

        同梱されているのは git の GPL-2.0 本文で、実際に配っている bash / coreutils の
        GPL-3.0 本文ではない。是正（本文の同梱・ソース提供の申出）は #2096 が持つ。
        """
        portable_git = next(c for c in sbom["components"] if c["name"] == "PortableGit")
        mismatch = _prop(portable_git, "doggies:license-text-mismatch") or ""
        assert "GPL-2.0" in mismatch and "GPL-3.0-or-later" in mismatch and "#2096" in mismatch

    def test_ac7_license_text_presence_is_visible_per_package(self, sbom):
        """AC-7: パッケージごとに license 本文の同梱有無が読める（#2096 の入力）。 # [LOGIC]"""
        bash = next(c for c in _by_eco(sbom, "msys2") if c["name"] == "bash")
        assert "同梱なし" in (_prop(bash, "doggies:license-text") or "")
        bundled = [
            c["name"] for c in _by_eco(sbom, "msys2") if (_prop(c, "doggies:license-text") or "").startswith("usr/")
        ]
        assert bundled == ["gcc-libs", "ncurses"], "閉包の 17 件で本文が入っているのは実測この 2 件だけ（#2096）"

    def test_ac5_shipped_copyleft_includes_bash(self, gen_sbom, sbom):
        """AC-5 / AC-6: 実際に配っている bash の GPL-3.0-or-later が見える。 # [LOGIC]"""
        assert _unscanned_required(gen_sbom, sbom) == []
        bash = next(c for c in _by_eco(sbom, "msys2") if c["name"] == "bash")
        assert gen_sbom.component_licenses(bash) == ["GPL-3.0-or-later"]
        assert "bash" in _forced_gpl(gen_sbom, sbom)


class TestBundledLicensesAreDeclaredAtThePin:
    """モデル重みの license を **pin の隣**で宣言する（#2129 の意思決定 5）。"""

    def test_ac6_every_model_declares_a_license(self, gen_sbom):
        """AC-6: ``MODELS`` の全エントリが ``license`` を持つ。 # [LOGIC]

        カタログに 1 件足したときに宣言を忘れたら落ちる（手で書いた在庫表は腐る）。
        """
        models = gen_sbom._ggml_models()
        assert models
        missing = [model["key"] for model in models if not model.get("license")]
        assert missing == [], f"MODELS に license の宣言が無い: {missing}"

    def test_ac6_model_licenses_reach_the_sbom(self, sbom):
        """AC-6: kotoba 系は Apache-2.0、whisper.cpp 系は MIT で出る。 # [LOGIC]"""
        models = {c["name"]: c for c in _by_eco(sbom, "model")}
        assert models["ggml:kotoba-v2"]["licenses"] == [{"license": {"id": "Apache-2.0"}}]
        assert models["ggml:large-v3-turbo"]["licenses"] == [{"license": {"id": "MIT"}}]
        assert _prop(models["ggml:kotoba-v2"], "doggies:license-source") == (
            "src/doggies/models/transcription.py (MODELS の license)"
        )

    def test_language_models_counted_with_licenses(self, sbom):
        from doggies.models.transcription import MODELS, STANDARD_FILES

        assets = {c["name"]: c for c in _by_eco(sbom, "model")}
        for group, keys in STANDARD_FILES.items():
            for key in keys:
                model = MODELS[key]
                item = assets["onnx:" + key]
                assert item["licenses"] == [
                    {"license": {"id": "Apache-2.0" if group.startswith("haas") else "CC-BY-4.0"}}
                ]
                assert item["scope"] == "required" and _prop(item, "doggies:default-fetch") == "true"
                assert _prop(item, "doggies:size-bytes") == str(model.size)
                assert item["hashes"] == [{"alg": "SHA-256", "content": model.sha256}]
                assert _prop(item, "doggies:url") == model.url
        others = [c for c in _by_eco(sbom, "model") if c["name"].startswith("ggml:")]
        assert others and all("hashes" not in c for c in others), "既存の 7 種には hash を載せない（動きを変えない）"

    def test_ac5_no_pending_license_gap_remains(self, gen_sbom, sbom):
        """AC-5: 保留台帳が空で、走査漏れも無い。 # [LOGIC]"""
        assert PENDING_LICENSE_GAPS == {}
        assert _unscanned_required(gen_sbom, sbom) == []


#: fixture の source path の macOS 側 prefix。
_SP = "/repo/.venv/lib/python3.12/site-packages"

#: Windows 側 prefix（``\\`` 区切り + ``Lib/``）。Windows レッグの TOC の形（#2168）。
_SP_WIN = "C:\\repo\\.venv\\Lib\\site-packages"

#: PyInstaller の TOC を最小限で再現した fixture（#2159）。
#:
#: **実物（``PYZ-00.toc`` 727KB / ``Analysis-00.toc`` 1.2MB）を commit せずに突合の規則を固定する**
#: ための素材。macOS 形式と Windows 形式の source path、site-packages 外（stdlib と自前スクリプト）、
#: metadata ディレクトリ、単一モジュール、site-packages 直下の拡張モジュール、``PYSOURCE`` の rthook を
#: 1 件ずつ含む。実測値そのものの検査は CI の run に委ねる（``desktop-sidecar-ci.yml``）。
BUNDLE_TOC_FIXTURE = {
    # PYZ-00.toc: (pyz のパス, [(module, source, kind), ...])
    "PYZ-00.toc": (
        "/build/doggies-desktop/PYZ-00.pyz",
        [
            ("PIL", f"{_SP}/PIL/__init__.py", "PYMODULE"),
            ("PIL.Image", f"{_SP}/PIL/Image.py", "PYMODULE"),
            # Windows 形式（``\`` 区切り + ``Lib/``）。macOS 形式と同じ distribution に解決される。
            ("click", f"{_SP_WIN}\\click\\__init__.py", "PYMODULE"),
            # 単一モジュールの distribution。
            ("Six_Pack", f"{_SP}/Six_Pack.py", "PYMODULE"),
            # site-packages 外（stdlib）。件数だけ数える。
            ("posixpath", "/usr/lib/python3.12/posixpath.py", "PYMODULE"),
            ("doggies", "/repo/src/doggies/__init__.py", "PYMODULE"),
        ],
    ),
    # Analysis-00.toc: 20 要素の tuple。TOC の list が複数箇所に散っている形を再現する。
    "Analysis-00.toc": (
        ["/repo/scripts/_doggies_entrypoint.py"],
        ["/repo/scripts"],
        ["pandas"],
        {},
        False,
        [
            # freezer が注ぐ rthook。成果物には入るが第三者 distribution ではない。
            ("pyi_rth_x", f"{_SP}/PyInstaller/hooks/rthooks/pyi_rth_x.py", "PYSOURCE"),
            # rthook が実行時に import する注入用モジュール。excludes でも外せない。
            ("_pyi_rth_utils", f"{_SP}/PyInstaller/fake-modules/_pyi_rth_utils/__init__.py", "PYMODULE"),
        ],
        "3.12.9",
        [
            ("PIL.ImageFile", f"{_SP}/PIL/ImageFile.py", "PYMODULE"),
            # metadata ディレクトリ。distribution に数えない。
            ("PIL-11.0.0.dist-info/METADATA", f"{_SP}/PIL-11.0.0.dist-info/METADATA", "DATA"),
            ("nine-1.0.egg-info/PKG-INFO", f"{_SP}/nine-1.0.egg-info/PKG-INFO", "DATA"),
            # site-packages 直下に置かれた拡張モジュール。
            ("_cffi_backend", f"{_SP}/_cffi_backend.cpython-312-darwin.so", "EXTENSION"),
            # data だけの同梱物（PYMODULE を 1 つも持たない package も数える）。
            ("dataonly/table.csv", f"{_SP}/dataonly/table.csv", "DATA"),
            # site-packages 外の data。
            ("core/README.md", "/repo/core/README.md", "DATA"),
        ],
    ),
}

#: ``importlib.metadata.packages_distributions()`` の形（top-level の import 名 → distribution の list）。
BUNDLE_DISTRIBUTIONS = {
    "PIL": ["pillow"],
    "click": ["Click"],
    "Six_Pack": ["six-pack"],
    "PyInstaller": ["pyinstaller"],
    "_cffi_backend": ["cffi"],
    "dataonly": ["data-only"],
}


#: **Windows レッグの実測を最小限で再現した TOC**（#2168）。``pywin32`` は site-packages に
#: ``win32/``（実体）と ``pywin32_system32/``（DLL）を置くが、dist-info の ``top_level.txt`` は
#: モジュール名しか並べないので ``packages_distributions()`` からはこの 2 つを引けない。
PYWIN32_TOC_FIXTURE = {
    "PYZ-00.toc": (
        "/build/doggies-desktop/PYZ-00.pyz",
        [
            ("win32.lib.win32con", f"{_SP_WIN}\\win32\\lib\\win32con.py", "PYMODULE"),
            # `top_level.txt` に在って引ける綴り。対応表を通らない側の対照。
            ("pythoncom", f"{_SP_WIN}\\pythoncom.py", "PYMODULE"),
        ],
    ),
    "Analysis-00.toc": (
        [],
        [],
        [],
        {},
        False,
        [
            ("win32api", f"{_SP_WIN}\\win32\\win32api.pyd", "EXTENSION"),
            ("pythoncom312.dll", f"{_SP_WIN}\\pywin32_system32\\pythoncom312.dll", "BINARY"),
            # 対応表に無い綴り。従来どおり名前で残ることの対照。
            ("mystery", f"{_SP_WIN}\\mystery\\__init__.py", "PYMODULE"),
        ],
        "3.12.9",
        [],
    ),
}

#: ``pywin32`` の ``top_level.txt`` が並べる**モジュール名**だけが引ける、という実測の形。
PYWIN32_DISTRIBUTIONS = {"pythoncom": ["pywin32"], "win32com": ["pywin32"], "win32api": ["pywin32"]}


def _write_bundle_toc(workpath: Path, fixture: dict) -> Path:
    workpath.mkdir(parents=True, exist_ok=True)
    for name, value in fixture.items():
        (workpath / name).write_text(repr(value), encoding="utf-8")
    return workpath


@pytest.fixture(scope="module")
def sidecar_ci_steps() -> list[dict]:
    """``desktop-sidecar-ci.yml`` の step 列（``tests/scripts/test_dep_scan.py`` と同じ読み方）。"""
    data = yaml.safe_load((REPO_ROOT / ".github/workflows/desktop-sidecar-ci.yml").read_text(encoding="utf-8"))
    return data["jobs"]["build"]["steps"]


class TestBundleDiff:
    """**SBOM の出荷集合は推論、sidecar の中身は実物**。その差を機械で測る（#2159）。

    出荷集合は ``uv.lock`` から論理的に導いている（#2158）が、PyInstaller が実際に詰めるのは
    modulegraph が静的に到達したものだけである。#2158 では依存の extra を辿っていなかったため
    ``cryptography`` が SBOM から抜けており、気付いたのは Dependabot の alert からだった
    —— SBOM 側からは検出できなかった。この test が固定するのは次の 3 つ:

    1. **実物の集合が決定論で取れる**（path の形・種別・metadata ディレクトリの扱い）
    2. **差の方向で扱いが違う**（申告漏れは落とす、過大申告は報告だけ）
    3. **検証が生成に漏れない**（``build_sbom()`` はビルド成果物もビルド venv も見ない）
    """

    @pytest.fixture
    def diff(self, gen_sbom, tmp_path):
        entries = gen_sbom.read_bundle_tocs(_write_bundle_toc(tmp_path / "doggies-desktop", BUNDLE_TOC_FIXTURE))
        return gen_sbom.build_bundle_diff(
            entries=entries,
            packages_distributions=BUNDLE_DISTRIBUTIONS,
            declared=["pillow", "Data_Only", "tzdata"],
        )

    @pytest.fixture
    def pywin32_diff(self, gen_sbom, tmp_path):
        """Windows レッグの実測を再現した差（#2168）。"""
        entries = gen_sbom.read_bundle_tocs(_write_bundle_toc(tmp_path / "doggies-desktop", PYWIN32_TOC_FIXTURE))
        return gen_sbom.build_bundle_diff(
            entries=entries, packages_distributions=PYWIN32_DISTRIBUTIONS, declared=["pywin32"]
        )

    def test_ac2_both_path_shapes_resolve_to_a_distribution(self, diff):
        """AC-2: macOS 形式と Windows 形式の source path が同じ規則で distribution に解決される。 # [LOGIC]

        Windows レッグ（``\\`` 区切り + ``Lib/site-packages``）を macOS で検証できないと、
        platform 専用の差（``pywin32`` 等）を見るための Windows レッグが机上になる。
        """
        assert "pillow" in diff["bundled"], "macOS 形式が解決できていない"
        assert "click" in diff["bundled"], "Windows 形式が解決できていない"

    def test_ac2_metadata_directories_are_not_counted(self, diff):
        """AC-2: ``.dist-info`` / ``.egg-info`` は distribution に数えない。 # [LOGIC]"""
        assert "nine" not in diff["bundled"]
        assert [name for name in diff["bundled"] if name.endswith(("-dist-info", "-egg-info"))] == []

    def test_ac2_freezer_runtime_machinery_is_not_a_third_party_distribution(self, diff):
        """AC-2: rthook（``PYSOURCE``）と ``PyInstaller/fake-modules/`` は突合の対象にしない。 # [LOGIC]

        成果物には物理的に入るが、PyInstaller の bootloader 例外の下で配布される PyInstaller
        自身の実行時機構であって、modulegraph が見つけた第三者 distribution ではない。しかも
        spec の excludes で外せない（外すと frozen バイナリが起動しない）ので、数えると外しよう
        のない名前が方向 1 に常駐して差が読めなくなる —— 実際 run 35047079481 の macOS レッグは
        ``PyInstaller`` を excludes へ入れた後も ``_pyi_rth_utils`` だけで方向 1 に残った。
        """
        assert "pyinstaller" not in diff["bundled"]

    def test_ac2_non_python_and_single_module_shapes_are_counted(self, diff):
        """AC-2: 拡張モジュール・data だけの package・単一モジュールも数える。 # [LOGIC]

        ``PYMODULE`` だけを見ると native extension と data 専用の同梱物が申告漏れのまま残る。
        """
        assert {"cffi", "data-only", "six-pack"} <= set(diff["bundled"])

    def test_ac2_outside_site_packages_is_counted_not_named(self, diff):
        """AC-2: site-packages 外は集合から外し、**件数だけ**残す（意思決定 5）。 # [LOGIC]

        stdlib と doggies 自身と hook の data で、実測 1,425 件ある。全列挙は差が読めなくなる
        ノイズだが、「落とした」事実は残す（原則 5）。
        """
        assert diff["dropped_outside"] == 3, "stdlib 2 件 + repo 直下の data 1 件"
        assert diff["unresolved_directories"] == []

    def test_ac2_names_are_pep503_normalized(self, diff):
        """AC-2: 両側を PEP 503 で正規化してから突き合わせる。 # [LOGIC]

        ``Click`` / ``Six_Pack`` / ``Data_Only`` のような綴り揺れが差として立つと、実在しない
        申告漏れで CI が落ちる。
        """
        assert "click" in diff["bundled"] and "six-pack" in diff["bundled"]
        assert "data-only" in diff["declared"], "宣言側も正規化されていない"
        assert "data-only" not in diff["missing_from_sbom"]

    def test_ac2_toc_layout_is_not_hardcoded(self, gen_sbom, tmp_path):
        """AC-2: ``Analysis-00.toc`` の tuple の位置に依存しない。 # [LOGIC]

        TOC の list は 20 要素 tuple の 6 箇所に散っていて、この配置は PyInstaller の版で動く。
        並びを入れ替えても同じ結果になることで「位置ではなく形で拾っている」を固定する。
        """
        shuffled = dict(BUNDLE_TOC_FIXTURE)
        shuffled["Analysis-00.toc"] = tuple(reversed(BUNDLE_TOC_FIXTURE["Analysis-00.toc"]))
        baseline = gen_sbom.read_bundle_tocs(_write_bundle_toc(tmp_path / "a", BUNDLE_TOC_FIXTURE))
        assert sorted(gen_sbom.read_bundle_tocs(_write_bundle_toc(tmp_path / "b", shuffled))) == sorted(baseline)

    def test_ac2_unresolvable_directory_is_named_not_dropped(self, gen_sbom, tmp_path):
        """AC-2: 詰めたのに名前を引けない site-packages 直下は**名前で**残す。 # [LOGIC]

        ビルドと違う venv でこのコマンドを走らせると方向 1 が静かに縮む。それに気付ける観測点
        （原則 5: 落としたものは「落とした」ことを残す）。
        """
        entries = gen_sbom.read_bundle_tocs(_write_bundle_toc(tmp_path / "doggies-desktop", BUNDLE_TOC_FIXTURE))
        diff = gen_sbom.build_bundle_diff(entries=entries, packages_distributions={}, declared=[])
        assert "PIL" in diff["unresolved_directories"] and "click" in diff["unresolved_directories"]
        assert diff["bundled"] == []

    def test_ac5_a_package_missing_from_the_sbom_fails(self, gen_sbom, monkeypatch, tmp_path):
        """AC-5: 方向 1（同梱だが SBOM に無い）が空でなければ非ゼロで終わる。 # [LOGIC]

        申告漏れだけが SBOM の信用を壊すので fail-closed。allowlist は置かない（意思決定 1・4）。
        """
        workpath = _write_bundle_toc(tmp_path / "doggies-desktop", BUNDLE_TOC_FIXTURE)
        monkeypatch.setattr(gen_sbom, "_shipped_python_packages", lambda: ({"pillow@1": {"name": "pillow"}}, {}))
        assert gen_sbom.diff_bundle(workpath) == 1

    def test_ac5_overstating_alone_passes(self, gen_sbom, monkeypatch, tmp_path):
        """AC-5: 方向 2（SBOM にあるが非同梱）だけなら 0 で終わる。 # [LOGIC]

        modulegraph は静的に到達したものしか詰めないので方向 2 はゼロにならない。過大申告は
        license と脆弱性の観点で安全側であり、ここで落とすと CI が永久に赤になる。
        """
        workpath = _write_bundle_toc(tmp_path / "doggies-desktop", BUNDLE_TOC_FIXTURE)
        names = ["pillow", "click", "six-pack", "cffi", "data-only", "tzdata", "pywin32"]
        declared = {f"{name}@1": {"name": name} for name in names}
        monkeypatch.setattr(gen_sbom, "_shipped_python_packages", lambda: (declared, {}))
        assert gen_sbom.diff_bundle(workpath) == 0

    def test_ac5_a_missing_toc_is_reported_not_silently_green(self, gen_sbom, tmp_path):
        """AC-5: TOC が無ければ非ゼロ。 # [LOGIC]

        ビルドが場所を変えたときに「差が 0 件だった」と読める形で緑になるのが最悪なので、
        読めなかったことを非ゼロで言う。
        """
        assert gen_sbom.diff_bundle(tmp_path / "nowhere") == 1

    def test_ac1_pywin32_is_resolved_through_the_table(self, pywin32_diff):
        """#2168 AC-1: ``win32`` / ``pywin32_system32`` が ``pywin32`` に引かれる。 # [LOGIC]

        ``top_level.txt`` を持つ distribution では ``importlib.metadata`` が RECORD からの推測を
        しないので、実体のディレクトリ名を引けないことがある。**同梱しているのに方向 2
        （SBOM にあるが非同梱）へ居座る**のは突合の目的に対して嘘になる。
        """
        assert "pywin32" in pywin32_diff["bundled"]
        assert pywin32_diff["not_bundled"] == [], "同梱しているのに方向 2 に残っている"
        assert pywin32_diff["missing_from_sbom"] == []

    def test_ac1_only_the_unresolvable_spellings_go_through_the_table(self, pywin32_diff):
        """#2168 AC-1: 対応表を通るのは metadata で引けなかった綴りだけ。 # [LOGIC]

        ``pythoncom`` は ``top_level.txt`` に在るので metadata 側で引け、対応表には出ない。
        表に無い綴り（``mystery``）は従来どおり名前で ``unresolved`` に残る（原則 5）。
        """
        assert pywin32_diff["aliased_directories"] == ["pywin32_system32 → pywin32", "win32 → pywin32"]
        assert pywin32_diff["unresolved_directories"] == ["mystery"]

    def test_ac1_the_table_names_distributions_that_are_actually_shipped(self, gen_sbom):
        """#2168 AC-1: 対応表の行き先が出荷集合に実在する名前である。 # [LOGIC]

        綴りを間違えた行き先は「引けた」ふりをして方向 2 に別名を増やすだけなので、
        **表の値を出荷集合と突き合わせて**固定する。
        """
        shipped = {gen_sbom._pep503(pkg["name"]) for pkg in gen_sbom._shipped_python_packages()[0].values()}
        assert {gen_sbom._pep503(name) for name in gen_sbom._DISTRIBUTION_ALIASES.values()} <= shipped

    def test_ac1_the_report_names_the_table_lookups(self, gen_sbom, pywin32_diff, capsys):
        """#2168 AC-1: 対応表で引いたことが出力に残る。 # [LOGIC]"""
        gen_sbom._emit_summary(gen_sbom._bundle_diff_report(Path("build/doggies-desktop"), pywin32_diff))
        text = capsys.readouterr().out
        assert "対応表で引いた site-packages 直下: 2 件" in text
        assert "win32 → pywin32" in text

    def test_ac1_the_report_names_both_directions(self, gen_sbom, diff, capsys):
        """AC-1: 件数だけでなく**名前**と落とした件数まで出す（原則 5）。 # [LOGIC]"""
        gen_sbom._emit_summary(gen_sbom._bundle_diff_report(Path("build/doggies-desktop"), diff))
        text = capsys.readouterr().out
        assert "詰めた distribution" in text and "`pillow`" in text
        assert "方向 1" in text and "方向 2" in text
        assert "site-packages 外で落としたエントリ" in text

    def test_ac1_the_summary_survives_a_non_utf8_stdout(self, gen_sbom, monkeypatch, diff):
        """AC-1: stdout の encoding が cp1252 でも要約が出せる。 # [LOGIC]

        Windows の既定 stdout は cp1252 で、日本語の要約をそのまま ``write()`` すると
        ``UnicodeEncodeError`` で落ちる。突合は通っているのに結果を出す所で死ぬと、
        「差が読めないまま赤」という一番たちの悪い形になる（run 35047717780 で実際に起きた）。
        """
        import io
        import sys

        raw = io.BytesIO()
        monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
        gen_sbom._emit_summary(gen_sbom._bundle_diff_report(Path("build/doggies-desktop"), diff))
        assert "詰めた distribution" in raw.getvalue().decode("utf-8")

    def test_ac1_the_summary_also_goes_to_the_step_summary(self, gen_sbom, monkeypatch, tmp_path):
        """AC-1: ``GITHUB_STEP_SUMMARY`` にも出る（``dep_scan._emit_summary`` と同型）。 # [LOGIC]"""
        target = tmp_path / "summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))
        gen_sbom._emit_summary("## body\n")
        assert target.read_text(encoding="utf-8") == "## body\n"

    def test_ac1_sidecar_ci_diffs_the_bundle_on_both_legs(self, sidecar_ci_steps):
        """AC-1: sidecar CI が macOS / Windows の両レッグで突合する。 # [LOGIC]

        ``pywin32`` のような platform 専用の差は片方にしか出ない（意思決定 3）ので、この step に
        ``if:`` が付いていないことまで固定する。実行結果の確認は CI の run に委ねる。
        """
        diff_steps = [step for step in sidecar_ci_steps if "--diff-bundle" in str(step.get("run", ""))]
        assert len(diff_steps) == 1, "sidecar CI が同梱物と SBOM を突き合わせていない"
        assert "if" not in diff_steps[0], "片方のレッグでしか走っていない（意思決定 3）"

    def test_ac1_the_diffed_workpath_is_the_one_pyinstaller_wrote(self, sidecar_ci_steps):
        """AC-1: 突合する workpath が、直前の PyInstaller step が書いた場所と一致する。 # [LOGIC]

        PyInstaller は ``--workpath`` の下に **spec のファイル名**でディレクトリを作る（``EXE`` の
        ``name`` ではない）。両者を別々に書くと spec を rename したときに黙ってズレて、TOC が
        読めないだけの失敗に化ける。2 つの step が同じ場所を指していることを機械で結ぶ。
        """
        runs = [str(step.get("run", "")) for step in sidecar_ci_steps]
        build = next(run for run in runs if "pyinstaller" in run and "--workpath" in run)
        words = build.split()
        workpath = words[words.index("--workpath") + 1]
        spec = next(word for word in words if word.endswith(".spec"))
        diffed = next(run.split("--diff-bundle")[1].split() for run in runs if "--diff-bundle" in run)
        assert diffed[0] == f"{workpath}/{Path(spec).stem}"

    def test_ac4_generation_never_reads_the_build_artifacts(self, gen_sbom, monkeypatch):
        """AC-4: 生成経路が TOC もビルド venv も**1 度も読まない**（#2127）。 # [LOGIC]

        検証（``--diff-bundle``）はホストとビルド成果物を見る。それが生成に漏れると、同じ
        commit から実行環境ごとに違う SBOM が出る状態に戻る。
        """

        def forbidden(*args, **kwargs):
            raise AssertionError("生成経路がビルド成果物を読んだ（#2127 の回帰）")

        monkeypatch.setattr(gen_sbom, "read_bundle_tocs", forbidden)
        monkeypatch.setattr(gen_sbom, "build_bundle_diff", forbidden)
        monkeypatch.setattr(gen_sbom, "diff_bundle", forbidden)
        assert gen_sbom.build_sbom(build_kind="slim")["components"]

    def test_ac4_the_sbom_is_identical_after_a_diff_bundle_run(self, gen_sbom, tmp_path):
        """AC-4: ``--diff-bundle`` を走らせても ``build_sbom()`` の出力が変わらない。 # [LOGIC]

        検証の動詞がホストとビルド成果物を見た副作用を、生成側へ一切残さないことの回帰ガード。
        """

        def identity(bom: dict) -> dict:
            return {"serialNumber": bom["serialNumber"], "components": bom["components"]}

        baseline = identity(gen_sbom.build_sbom(build_kind="slim"))
        assert gen_sbom.diff_bundle(_write_bundle_toc(tmp_path / "doggies-desktop", BUNDLE_TOC_FIXTURE)) in (0, 1)
        assert identity(gen_sbom.build_sbom(build_kind="slim")) == baseline


class TestThirdPartyNotices:
    """配布物に同梱する第三者ライセンス告知の契約（#2096）。

    守るのは 3 つ:

    1. **告知の集合が SBOM の ``required`` と一致する**（告知だけが古くなる状態を作らない）
    2. **本文リンクの無い部品が 0**。無いなら生成が落ちる（fail-closed。#2128 と同じ思想）
    3. **生成がホストもネットワークも見ない**（#2127 と同じ）

    本文の**中身**は検査しない —— vendor した byte 列が SPDX のものであることは
    ``scripts/licenses/SOURCES.md`` の sha256 が示す。
    """

    @pytest.fixture(scope="class")
    def notices(self, gen_sbom, sbom) -> str:
        return gen_sbom.build_notices(sbom)

    def _required(self, sbom: dict) -> list[dict]:
        return [c for c in sbom["components"] if c["scope"] == "required"]

    def test_ac1_the_notice_covers_exactly_the_required_set(self, gen_sbom, sbom, notices):
        """AC-1: 告知の集合が SBOM の ``required`` と**一致**する。 # [LOGIC]

        件数ではなく**多重集合**で比べる。件数だけだと「1 件落として 1 件増えた」が緑になるし、
        集合にすると SBOM 側の重複（実測: npm の ``scheduler`` が lockfile の 2 か所に出る）を
        告知側で握り潰しても気づけない。
        """
        listed = sorted(row["label"] for row in gen_sbom._notice_rows(sbom))
        expected = sorted(
            f"{c['name']}@{c['version']}" if c.get("version") else c["name"] for c in self._required(sbom)
        )
        assert listed == expected
        assert f"{len(expected)} 件" in notices, "件数の自己申告が本文に無い"

    def test_ac1_every_row_carries_name_version_license_and_purl(self, gen_sbom, sbom, notices):
        """AC-1: 各行が 名前・版・license 式・purl を持つ。 # [LOGIC]

        purl は「誰の著作物か」を一意に指すので、copyright 行を集めない（非目標）代わりの
        識別子になる。**purl を持つ component の purl が本文に出ていること**を見る。
        """
        for component in self._required(sbom):
            if purl := component.get("purl"):
                assert f"`{purl}`" in notices, f"purl が告知に無い: {component['name']}"

    def test_ac1_corresponding_sources_carry_the_asset_name_and_sha256(self, gen_sbom, sbom, notices):
        """AC-1 / AC-5: GPL / LGPL の節が資産名と各 sha256 を持つ。 # [LOGIC]"""
        version = sbom["metadata"]["component"]["version"]
        assert gen_sbom.CORRESPONDING_SOURCES_ASSET.format(version=version) in notices

        forced = [c for c in self._required(sbom) if gen_sbom.forced_copyleft(c)]
        assert forced, "copyleft が 1 件も見えていない（集計が壊れた疑い）"
        for component in forced:
            digest = _prop(component, "doggies:source-sha256")
            url = _prop(component, "doggies:source-url")
            if url:  # 親（PortableGit）は子の集合なので tarball を持たない
                assert digest, f"Corresponding Source の sha256 が無い: {component['name']}"
                assert digest in notices and url in notices

    def test_ac5_the_release_packs_exactly_what_the_notice_promises(self, gen_sbom, sbom, notices):
        """AC-5: ``--corresponding-sources``（release が読む）と告知の記載が一致する。 # [LOGIC]

        集合が 2 つあると、告知に載っているのに資産に入っていない（またはその逆）という
        食い違いが誰にも気づかれずに出荷される。**同じ sha256 が両方に出ること**で縛る。
        """
        entries = gen_sbom.corresponding_sources(sbom)
        assert entries, "提供対象が 1 件も無い（台帳が壊れた疑い）"
        for entry in entries:
            assert entry["sha256"] in notices, f"告知に sha256 が無い: {entry['name']}"
            assert entry["url"] in notices
        # 告知に出る sha256 は提供する分だけ（余分な約束をしない）。
        assert sorted(re.findall(r"`([0-9a-f]{64})`", notices)) == sorted(e["sha256"] for e in entries)

    def test_ac6_the_notice_records_the_bundled_license_txt_mismatch(self, notices):
        """AC-6: 同梱の ``LICENSE.txt`` が実体と一致しないことが書いてある。 # [LOGIC]"""
        assert "vendor/portable-git/LICENSE.txt" in notices
        assert "GPL **v2**" in notices

    def test_ac2_every_required_license_id_has_a_vendored_text(self, gen_sbom, sbom):
        """AC-2: ``required`` が使う SPDX id 全部の標準本文が vendor されている。 # [LOGIC]"""
        missing = sorted(
            {
                license_id
                for component in self._required(sbom)
                for license_id in gen_sbom.component_license_ids(component)[0]
                if not (gen_sbom.LICENSE_TEXTS / f"{license_id}.txt").is_file()
            }
        )
        assert missing == [], f"本文が無い（--refresh-license-texts が要る）: {missing}"

    def test_ac2_sources_md_records_where_each_text_came_from(self, gen_sbom):
        """AC-2: ``SOURCES.md`` に取得元 URL・取得日・sha256 があり、実物と一致する。 # [LOGIC]

        「vendor したもの」と「SPDX が配っているもの」が同じであることの根拠がここにある。
        """
        text = (gen_sbom.LICENSE_TEXTS / gen_sbom.LICENSE_TEXT_SOURCES).read_text(encoding="utf-8")
        rows = re.findall(r"^\| `(\S+\.txt)` \| <(\S+)> \| \d{4}-\d{2}-\d{2} \| `([0-9a-f]{64})` \|$", text, re.M)
        assert sorted(name for name, _, _ in rows) == sorted(p.name for p in gen_sbom.LICENSE_TEXTS.glob("*.txt")), (
            "SOURCES.md と vendor 済みの本文が食い違う"
        )
        for name, url, digest in rows:
            body = (gen_sbom.LICENSE_TEXTS / name).read_bytes()
            assert hashlib.sha256(body).hexdigest() == digest, f"本文が改変されている: {name}"
            assert url == gen_sbom.SPDX_TEXT_URL.format(license_id=name.removesuffix(".txt"))

    def test_ac2_a_missing_text_fails_the_generation_closed(self, gen_sbom, sbom, tmp_path, monkeypatch):
        """AC-2: 本文が 1 つ欠けたら**生成が落ちる**（黙って本文リンクを落とさない）。 # [LOGIC]"""
        partial = tmp_path / "licenses"
        partial.mkdir()
        for source in gen_sbom.LICENSE_TEXTS.glob("*.txt"):
            if source.stem != "MIT":
                (partial / source.name).write_bytes(source.read_bytes())
        monkeypatch.setattr(gen_sbom, "LICENSE_TEXTS", partial)

        with pytest.raises(SystemExit) as exc:
            gen_sbom.build_notices(sbom)
        # **原因の id を全部出す**（件数だけだと「どれを取り直すか」が分からない。原則 5）。
        assert "MIT" in str(exc.value)
        assert "--refresh-license-texts" in str(exc.value)

    def test_ac3_no_required_component_is_left_without_a_license_text(self, gen_sbom, sbom):
        """AC-3: 本文リンクの無い部品が 0（``licenses`` を持つ限り）。 # [LOGIC]

        ``licenses`` キーが無いものは「第三者の license を言い直す対象ではない」ことが
        ``NOTICE_NO_LICENSE_REASONS`` に理由つきで書いてあり、告知には理由が出る。
        """
        for row in gen_sbom._notice_rows(sbom):
            if row["component"].get("licenses"):
                assert row["ids"], f"本文リンクが無い: {row['label']}"
            else:
                assert row["reason"], f"licenses が無いのに理由も無い: {row['label']}"

    def test_ac3_the_notice_and_the_copyleft_gate_share_one_exemption_rule(self, gen_sbom, sbom):
        """AC-3: ``licenses`` 無しの免除が copyleft ゲートと**同じ関数**で決まる。 # [LOGIC]

        告知側で免除を独自に増やせないことの回帰ガード（免除が 2 か所に散ると片方が腐る）。
        ``bundled`` は絶対に免除されない —— ここが一番危ない（#2128）。
        """
        for row in gen_sbom._notice_rows(sbom):
            expected = "" if row["component"].get("licenses") else gen_sbom.license_exemption(row["component"])
            assert row["reason"] == expected, row["label"]
        assert "bundled" not in gen_sbom.LICENSE_EXEMPT_ECOSYSTEMS
        # ecosystem=cargo 全体を免除しない（第三者 crate まで検査の外へ落ちる）。
        assert "cargo" not in gen_sbom.LICENSE_EXEMPT_ECOSYSTEMS
        assert gen_sbom.license_exemption({"properties": [{"name": "doggies:cargo-source", "value": "workspace"}]})

    def test_ac3_msys2_freeform_licenses_are_resolved_upstream_with_a_url(self, gen_sbom, sbom):
        """AC-3: 版が読めない msys2 の申告が、人が確認した SPDX id になっている。 # [LOGIC]

        **URL と確認日が SBOM に出ること**まで見る。レビュアーが開いて追認できないなら
        「人が確認した」と言えない。
        """
        overridden = {key.split("@")[0] for key in gen_sbom.MSYS2_LICENSE_OVERRIDES}
        assert overridden, "override 表が空"
        for component in self._required(sbom):
            if component["name"] not in overridden or _prop(component, "doggies:ecosystem") != "msys2":
                continue
            key = f"{component['name']}@{component['version']}"
            override = gen_sbom.MSYS2_LICENSE_OVERRIDES[key]
            assert gen_sbom.component_license_ids(component)[1] == [], f"自由文が残っている: {key}"
            source = _prop(component, "doggies:license-source") or ""
            assert override["source"] in source and override["confirmed"] in source

    def test_ac3_the_override_table_can_only_shrink(self, gen_sbom):
        """AC-3: 自由文でなくなった項目が override 表に残っていたら落ちる。 # [LOGIC]

        ``ACKNOWLEDGED_GPL_OBLIGATIONS`` と同じ規律 —— **人の判断の台帳は縮むしかない**。
        上流が ``%LICENSE%`` を直したのに override が残ると、doggies が古い判断を上書きし
        続ける（それを 1 年後に誰も知らない）。
        """
        inventory = gen_sbom._load_portable_git_inventory()
        freeform = {
            f"{p['name']}@{p['version']}"
            for entry in inventory.values()
            for p in entry["packages"]
            if p.get("license_names")
        }
        stale = sorted(key for key in gen_sbom.MSYS2_LICENSE_OVERRIDES if key not in freeform)
        assert stale == [], f"台帳が自由文でなくなった。MSYS2_LICENSE_OVERRIDES から消すこと: {stale}"

    def test_ac3_an_override_is_keyed_by_version_so_a_bump_drops_it(self, gen_sbom):
        """AC-3: 版が上がれば override が外れ、自由文に戻る（黙って古い判断を使わない）。 # [LOGIC]"""
        package = {"name": "libreadline", "version": "8.3.003-1", "licenses": [], "license_names": ["GPL"]}
        assert gen_sbom._msys2_resolved_licenses(package) == (["GPL-3.0-or-later"], [])
        assert gen_sbom._msys2_resolved_licenses({**package, "version": "9.0.0-1"}) == ([], ["GPL"])

    def test_ac4_the_inventory_records_a_corresponding_source_for_every_package(self, gen_sbom):
        """AC-4: 台帳の各パッケージが source tarball の URL と sha256 を持つ。 # [LOGIC]"""
        inventory = gen_sbom._load_portable_git_inventory()
        packages = [p for entry in inventory.values() for p in entry["packages"]]
        assert packages, "台帳が空（--refresh-portable-git が要る）"
        for package in packages:
            expected = gen_sbom.MSYS2_SOURCE_PACKAGES.get(package["name"], package["name"])
            assert package["source_package"] == expected
            assert package["source_url"] == gen_sbom.MSYS2_SOURCE_URL.format(name=expected, version=package["version"])
            assert re.fullmatch(r"[0-9a-f]{64}", package["source_sha256"]), package["name"]

    def test_ac9_the_notice_is_identical_with_an_empty_home(self, gen_sbom, notices, monkeypatch, tmp_path):
        """AC-9: ``HOME`` を空にしても告知が完全一致する。 # [LOGIC]"""
        monkeypatch.setattr(gen_sbom.Path, "home", classmethod(lambda cls: tmp_path))
        assert gen_sbom.build_notices(gen_sbom.build_sbom(build_kind="slim")) == notices

    def test_the_generation_never_reaches_the_network(self, gen_sbom, sbom, monkeypatch):
        """生成経路が取得器を**1 度も呼ばない**（#2127 と同じ形の言い切り）。 # [LOGIC]"""

        def forbidden(*args, **kwargs):
            raise AssertionError("生成経路がネットワークを見た（#2127 の回帰）")

        monkeypatch.setattr(gen_sbom, "_download", forbidden)
        monkeypatch.setattr(gen_sbom, "_sha256_of_url", forbidden)
        assert gen_sbom.build_notices(sbom)

    def test_write_notices_copies_the_texts_byte_for_byte(self, gen_sbom, tmp_path):
        """AC-6: 同梱する本文が vendor 済みの byte 列と 1 bit も違わない。 # [LOGIC]

        読み書きで改行や encoding を触ると、同梱物が「SPDX が配っている本文」でなくなる。
        """
        target = gen_sbom.write_notices(tmp_path, build_kind="slim")
        assert target.name == gen_sbom.NOTICES_FILENAME
        copied = sorted((tmp_path / gen_sbom.LICENSE_TEXTS_DIRNAME).glob("*.txt"))
        assert copied, "本文が 1 つも同梱されていない"
        for path in copied:
            assert path.read_bytes() == (gen_sbom.LICENSE_TEXTS / path.name).read_bytes()
        # NOTICE の相対リンクがこの配置でそのまま解決する（配布物でも同じ並び）。
        for path in copied:
            assert f"({gen_sbom.LICENSE_TEXTS_DIRNAME}/{path.name})" in target.read_text(encoding="utf-8")


class TestHuskyFontInventory:
    def test_fonts_match_manifest_and_are_included_in_notices(self, gen_sbom, sbom):
        import hashlib

        root = REPO_ROOT / "src/doggies/fonts/husky"
        manifest = json.loads((root / "manifest.json").read_text())
        fonts = [c for c in sbom["components"] if c["name"].startswith("NotoSansJP-")]
        assert len(fonts) == 2
        for component in fonts:
            entry = manifest["fonts"][component["name"].rsplit("-", 1)[1].lower()]
            assert component["scope"] == "required"
            assert component["licenses"] == [{"license": {"id": "OFL-1.1"}}]
            assert component["hashes"][0]["content"] == hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest()
            assert component["copyright"] == manifest["copyright"]
        rows = gen_sbom._notice_rows(sbom)
        assert len([r for r in rows if r["component"]["name"].startswith("NotoSansJP-")]) == 2

    @pytest.mark.parametrize("autocrlf", ["false", "true"])
    def test_checkout_preserves_pinned_assets(self, gen_sbom, tmp_path, monkeypatch, autocrlf):
        import shutil
        import subprocess

        relative = Path("src/doggies/fonts/husky")
        root = tmp_path / relative
        shutil.copytree(REPO_ROOT / relative, root)
        shutil.copyfile(REPO_ROOT / ".gitattributes", tmp_path / ".gitattributes")
        expected = gen_sbom._husky_font_components()
        empty_attributes = tmp_path / "empty-attributes"
        empty_attributes.touch()

        def git(*args):
            return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True)

        git("init")
        git("config", "core.attributesFile", str(empty_attributes))
        git("config", "core.autocrlf", "false")
        git("add", ".gitattributes", relative.as_posix())
        shutil.rmtree(root)
        (tmp_path / ".gitattributes").unlink()
        git("config", "core.autocrlf", autocrlf)
        git("checkout-index", "--all", "--force")

        license_bytes = (root / "OFL.txt").read_bytes()
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        assert len(license_bytes) == 4388
        assert b"\r\n" not in license_bytes
        assert hashlib.sha256(license_bytes).hexdigest() == manifest["license_sha256"]
        monkeypatch.setattr(gen_sbom, "REPO_ROOT", tmp_path)
        assert gen_sbom._husky_font_components() == expected

    @pytest.mark.parametrize(
        ("filename", "reason"),
        [
            ("OFL.txt", "husky_font_license_checksum_mismatch"),
            ("NotoSansJP-Regular.ttf", "husky_font_checksum_mismatch"),
            ("NotoSansJP-Bold.ttf", "husky_font_checksum_mismatch"),
        ],
    )
    def test_tampered_font_inventory_fails_closed(self, gen_sbom, tmp_path, monkeypatch, filename, reason):
        import shutil

        root = tmp_path / "src/doggies/fonts/husky"
        shutil.copytree(REPO_ROOT / "src/doggies/fonts/husky", root)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        expected = (
            manifest["license_sha256"]
            if filename == "OFL.txt"
            else next(entry["sha256"] for entry in manifest["fonts"].values() if entry["file"] == filename)
        )
        (root / filename).write_bytes(b"tampered")
        monkeypatch.setattr(gen_sbom, "REPO_ROOT", tmp_path)
        with pytest.raises(ValueError, match=reason) as exc:
            gen_sbom._husky_font_components()
        assert f"asset=src/doggies/fonts/husky/{filename}" in str(exc.value)
        assert f"expected_sha256={expected}" in str(exc.value)
        assert f"actual_sha256={hashlib.sha256(b'tampered').hexdigest()}" in str(exc.value)


def test_default_files_match_setup_and_exclude_other_bundles(gen_sbom, tmp_path, monkeypatch):
    from doggies.models.transcription import STANDARD_FILES

    assert gen_sbom._default_model_keys() == {key for group in STANDARD_FILES.values() for key in group}
    source = tmp_path / "src/doggies/models/transcription.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        'STANDARD_MODEL_IDS = ("a",)\n'
        'MODEL_BUNDLES = {"a": ModelBundle(files=("a", "b")), "extra": ModelBundle(files=("extra",))}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(gen_sbom, "REPO_ROOT", tmp_path)
    assert gen_sbom._default_model_keys() == {"a", "b"}
