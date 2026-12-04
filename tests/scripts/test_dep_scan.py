"""``scripts/dep_scan.py`` と ``.github/workflows/dep-scan.yml`` の契約（#2132 / #2134）。

**この test が守るのは「週次スキャンが嘘をつかず、同じことを二度言わないこと」**である。
finding の件数や個々の advisory は advisory DB が動けば変わるので固定しない。固定するのは:

1. **走査対象が SBOM の出荷集合と一致する**（``gen_sbom`` と同じ関数を呼んでいること）。
   ここがずれると「SBOM に載っているのに走査されない依存」が静かに生まれる
2. **ツール出力に無い値を捏造しない**（severity を ``unknown`` へ丸めない）
3. **受け取り口は 1 本の rolling Issue で、変化があった週だけ鳴る**（#2134）。鍵集合を
   照合し、差分がゼロなら本文もコメントも触らない
4. **発見では赤くならず、機械の失敗でだけ赤くなる**（意思決定 2）
5. **workflow のトリガと権限**（PR ゲートにしない・push: main を回さない・起票権限を明示する）

節の AC 番号は **#2132 の体系**（AC-2 正規化 / AC-3 走査対象 / AC-4 rolling Issue の同期 /
AC-5 exit code / AC-6 描画 / AC-7 yaml）のままにしてある。#2134 の AC はここに 1 対 1 では
乗らないので、各 test の docstring で ``#2134 AC-n`` として紐づける。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "dep-scan.yml"


def _load(name: str):
    """``scripts/`` は package ではないので spec から直接ロードする。

    ``dep_scan`` / ``gen_sbom`` はどちらも doggies を import しない（CI が依存ツリーを
    払わずに走れるようにするため）。その性質をこの読み込み方自体が示す。
    """
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclass は文字列註釈（``from __future__ import annotations``）を解決するために
    # ``sys.modules[cls.__module__]`` を引く。登録しないと定義時点で AttributeError になる。
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def dep_scan():
    return _load("dep_scan")


@pytest.fixture(scope="module")
def workflow() -> dict:
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    # PyYAML は `on:` を bool の True として読む（YAML 1.1）。
    data["on"] = data.get("on", data.get(True))
    return data


@pytest.fixture(scope="module")
def workflow_text() -> str:
    return WORKFLOW_PATH.read_text(encoding="utf-8")


# --- fixture: 3 ツールの JSON 出力（実測した形を写したもの） ----------------------


PIP_AUDIT_JSON = {
    "dependencies": [
        {"name": "openai-codex", "version": "0.0.0.dev0", "vulns": []},
        {
            "name": "click",
            "version": "8.3.2",
            "vulns": [
                {
                    "id": "PYSEC-2026-2132",
                    "fix_versions": ["8.3.3"],
                    "aliases": ["GHSA-47fr-3ffg-hgmw", "CVE-2026-7246"],
                    "description": "Pallets Click contains a command injection vulnerability in click.edit().",
                }
            ],
        },
    ],
    "fixes": [],
}

NPM_AUDIT_JSON = {
    "auditReportVersion": 2,
    "vulnerabilities": {
        "react-router": {
            "name": "react-router",
            "severity": "high",
            "via": [
                {
                    "source": 1138769,
                    "name": "react-router",
                    "title": "React Router: RSC Mode CSRF Bypass",
                    "url": "https://github.com/advisories/GHSA-qwww-vcr4-c8h2",
                    "severity": "high",
                    "range": ">=7.12.0 <7.18.2",
                }
            ],
            "range": "7.12.0 - 7.18.1",
            "nodes": ["node_modules/react-router"],
            "fixAvailable": {"name": "react-router", "version": "7.18.2", "isSemVerMajor": False},
        },
        # via が文字列の項目は「他の package の脆弱性の波及」であって advisory ではない。
        "react-router-dom": {
            "name": "react-router-dom",
            "severity": "high",
            "via": ["react-router"],
            "range": "7.12.0-pre.0 - 7.18.1",
            "nodes": ["node_modules/react-router-dom"],
            "fixAvailable": True,
        },
    },
    "metadata": {"vulnerabilities": {"total": 2}},
}

NPM_LOCK_VERSIONS = {
    "node_modules/react-router": "7.18.0",
    "node_modules/react-router-dom": "7.18.0",
}

CARGO_AUDIT_JSON = {
    "vulnerabilities": {
        "found": True,
        "count": 1,
        "list": [
            {
                "advisory": {
                    "id": "RUSTSEC-2026-0195",
                    "package": "quick-xml",
                    "title": "Unbounded namespace-declaration allocation in NsReader",
                    "aliases": [],
                    "cvss": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H",
                    "url": "https://github.com/tafia/quick-xml/issues/970",
                },
                "versions": {"patched": [">=0.41.0"], "unaffected": []},
                "package": {"name": "quick-xml", "version": "0.39.4"},
            }
        ],
    },
    "warnings": {"unmaintained": [{"kind": "unmaintained"}], "yanked": []},
}


@pytest.fixture
def tool_outputs(tmp_path: Path) -> dict[str, Path]:
    paths = {}
    for name, payload in (
        ("pip-audit", PIP_AUDIT_JSON),
        ("npm-desktop", NPM_AUDIT_JSON),
        ("cargo-audit", CARGO_AUDIT_JSON),
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths[name] = path
    return paths


def _pip_audit_dir(tmp_path: Path, output: str | dict = PIP_AUDIT_JSON) -> Path:
    """``emit-requirements --out-dir`` と workflow のループが残す形（要求ファイルと対の .json）。"""
    directory = tmp_path / "pypi"
    directory.mkdir(exist_ok=True)
    (directory / "requirements-1.txt").write_text("requests==2.31.0\n", encoding="utf-8")
    text = output if isinstance(output, str) else json.dumps(output)
    (directory / "requirements-1.json").write_text(text, encoding="utf-8")
    return directory


def _complete_report_args(dep_scan, monkeypatch, tmp_path: Path, *, pip_audit_dir: Path | None = None) -> list[str]:
    """3 source の妥当な空出力と、CLI の完全な引数を用意する。"""
    root = tmp_path / "repo"
    audits = tmp_path / "audits"
    audits.mkdir(exist_ok=True)

    pypi = pip_audit_dir or _pip_audit_dir(tmp_path, {"dependencies": [], "fixes": []})
    npm_payload = {"auditReportVersion": 2, "vulnerabilities": {}}
    npm_paths = {}
    for source_id in ("desktop",):
        source = _source(dep_scan, source_id)
        lockfile = root / source.lockfile
        lockfile.parent.mkdir(parents=True, exist_ok=True)
        lockfile.write_text(json.dumps({"lockfileVersion": 3, "packages": {}}), encoding="utf-8")
        audit = audits / f"npm-{source_id}.json"
        audit.write_text(json.dumps(npm_payload), encoding="utf-8")
        npm_paths[source_id] = audit

    cargo = audits / "cargo.json"
    cargo.write_text(
        json.dumps({"vulnerabilities": {"found": False, "count": 0, "list": []}, "warnings": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(dep_scan, "REPO_ROOT", root)
    return [
        "report",
        "--pip-audit-dir",
        str(pypi),
        "--npm-audit",
        f"desktop={npm_paths['desktop']}",
        "--cargo-audit",
        str(cargo),
    ]


@pytest.fixture
def repo_root_with_lock(tmp_path: Path) -> Path:
    """``desktop/package-lock.json`` だけを持つ最小の repo root（npm の版解決用）。"""
    lock = tmp_path / "desktop" / "package-lock.json"
    lock.parent.mkdir(parents=True)
    lock.write_text(
        json.dumps({"lockfileVersion": 3, "packages": {k: {"version": v} for k, v in NPM_LOCK_VERSIONS.items()}}),
        encoding="utf-8",
    )
    return tmp_path


def _source(dep_scan, source_id: str):
    return next(s for s in dep_scan.SOURCES if s.id == source_id)


# --- AC-2: 正規化 ---------------------------------------------------------------


def test_ac2_pip_audit_findings_carry_the_six_fields_and_no_severity(dep_scan):
    findings = dep_scan.normalize_pip_audit(PIP_AUDIT_JSON, _source(dep_scan, "pypi"))
    assert len(findings) == 1
    finding = findings[0]
    assert (finding.ecosystem, finding.name, finding.version) == ("pypi", "click", "8.3.2")
    assert finding.lockfile == "uv.lock"
    assert finding.advisory == "PYSEC-2026-2132"
    assert finding.url == "https://osv.dev/vulnerability/PYSEC-2026-2132"
    # pip-audit は severity を出さない。**無いものを unknown へ丸めない**（意思決定 5）。
    assert finding.severity is None
    assert finding.fix_versions == ("8.3.3",)
    assert "GHSA-47fr-3ffg-hgmw" in finding.aliases


def test_ac2_npm_findings_resolve_version_from_lockfile_and_keep_severity(dep_scan):
    findings = dep_scan.normalize_npm_audit(NPM_AUDIT_JSON, _source(dep_scan, "desktop"), NPM_LOCK_VERSIONS)
    # via が文字列だけの react-router-dom は advisory を持たないので finding にしない。
    assert [f.name for f in findings] == ["react-router"]
    finding = findings[0]
    # npm audit は脆弱な range しか返さない。版は lockfile の node path から引く。
    assert finding.version == "7.18.0"
    assert finding.advisory == "GHSA-qwww-vcr4-c8h2"
    assert finding.url == "https://github.com/advisories/GHSA-qwww-vcr4-c8h2"
    assert finding.lockfile == "desktop/package-lock.json"
    assert finding.severity == "high"
    assert finding.fix_versions == ("7.18.2",)


def test_ac2_cargo_findings_use_canonical_advisory_url_and_no_severity(dep_scan):
    findings = dep_scan.normalize_cargo_audit(CARGO_AUDIT_JSON, _source(dep_scan, "desktop-tauri"))
    assert len(findings) == 1
    finding = findings[0]
    assert (finding.ecosystem, finding.name, finding.version) == ("cargo", "quick-xml", "0.39.4")
    assert finding.lockfile == "desktop/src-tauri/Cargo.lock"
    # ツールの url は upstream の issue を指す。advisory ページは id から導く。
    assert finding.url == "https://rustsec.org/advisories/RUSTSEC-2026-0195.html"
    # cvss ベクタはあるが severity ラベルは無い。ラベルを捏造しない。
    assert finding.severity is None
    assert finding.fix_versions == (">=0.41.0",)


def test_ac2_cargo_warnings_are_not_filed_but_logged(dep_scan, caplog):
    with caplog.at_level(logging.INFO, logger="dep_scan"):
        findings = dep_scan.normalize_cargo_audit(CARGO_AUDIT_JSON, _source(dep_scan, "desktop-tauri"))
    assert all(f.advisory.startswith("RUSTSEC-") for f in findings)
    assert "unmaintained" in caplog.text


# --- AC-3: 走査対象の集合 --------------------------------------------------------


def test_ac3_python_scan_set_equals_sbom_shipped_set(dep_scan):
    """走査対象は **SBOM の出荷集合そのもの**。同じ関数を呼ぶので原理的にずれない。"""
    # 鍵は name@version（uv.lock の resolution fork。#2159）。走査対象も版ごとに 1 行出る。
    shipped = _load("gen_sbom")._shipped_python_packages()[0]
    emitted = {line.replace("==", "@") for line in dep_scan.shipped_python_requirements()}
    assert emitted == set(shipped)
    assert emitted, "uv.lock から出荷集合が読めていない"


def test_ac3_sources_match_the_lockfiles_the_sbom_counts(dep_scan):
    assert [s.lockfile for s in dep_scan.SOURCES] == [
        "uv.lock",
        "desktop/package-lock.json",
        "desktop/src-tauri/Cargo.lock",
    ]
    # dev の含有は gen_sbom.py の「何を出荷集合とみなすか」の表に従う。
    assert {s.id: s.dev_included for s in dep_scan.SOURCES} == {
        "pypi": False,
        "desktop": False,
        "desktop-tauri": True,
    }
    # dev 除外の指定は dev_included から導く（yaml と二重に持たないため）。
    assert {s.id: s.audit_flags for s in dep_scan.SOURCES} == {
        "pypi": (),
        "desktop": ("--omit=dev",),
        "desktop-tauri": (),
    }


def test_ac3_out_of_scope_lockfiles_are_named_with_a_reason(dep_scan):
    """対象外は黙って落とさず名前を残す（憲章 5）。"""
    out_of_scope = dict(dep_scan.OUT_OF_SCOPE_LOCKFILES)
    assert set(out_of_scope) == {
        "rust/doggies-systap/Cargo.lock",
    }
    assert all(reason for reason in out_of_scope.values())
    scanned = {s.lockfile for s in dep_scan.SOURCES}
    assert not (scanned & set(out_of_scope))


def test_ac3_workflow_invocation_matches_the_sources_table(dep_scan, workflow, workflow_text):
    """yaml の起動引数は ``SOURCES`` の宣言と一致していなければならない。

    dev の含有を yaml と Python が別々に持つと、片方だけ直したときに「SBOM に載って
    いるのに走査されない依存」が静かに生まれる。ここが 2 つを縫い止める。
    """
    steps = {step.get("name", ""): step for step in workflow["jobs"]["scan"]["steps"]}
    invocations = {
        "desktop": next(step for name, step in steps.items() if "npm (desktop" in name),
        "desktop-tauri": next(step for name, step in steps.items() if name.startswith("Audit cargo")),
    }
    for source_id, step in invocations.items():
        source = _source(dep_scan, source_id)
        assert ("--omit=dev" in step["run"]) is ("--omit=dev" in source.audit_flags), source_id

    assert invocations["desktop"]["working-directory"] == "desktop"
    assert _source(dep_scan, "desktop-tauri").lockfile in invocations["desktop-tauri"]["run"]
    # 対象外の lockfile はワークフローにも現れない。
    assert "rust/doggies-systap" not in workflow_text


# --- AC-4: rolling Issue の同期（#2134 AC-1〜AC-5）---------------------------------


_NOW = datetime(2026, 9, 14, 6, 23, tzinfo=UTC)

#: run 34754040603（2026-09-13、dry-run）の実測内訳。advisory 54 件 / component@version
#: 13 件という**この数字が #2134 の出発点**なので、fixture にそのまま写す。
MEASURED_PYPI = (
    ("aiohttp", "3.12.0", 14),
    ("pillow", "11.0.0", 13),
    ("starlette", "0.47.0", 5),
    ("python-multipart", "0.0.18", 5),
    ("pyjwt", "2.9.0", 5),
    ("mcp", "1.9.0", 3),
    ("pydantic-settings", "2.6.0", 1),
    ("idna", "3.10", 1),
    ("click", "8.3.2", 1),
)
MEASURED_NPM = (("image-size", "1.1.1", 2), ("react-router", "7.18.0", 1))
MEASURED_CARGO = (("quick-xml", "0.39.4", 2), ("rkyv", "0.7.44", 1))

_KEYS_LINE = re.compile(r"<!-- dep-scan-keys: (?P<keys>.*) -->")


def _pip_audit_payload(mix) -> dict:
    deps, serial = [], 0
    for name, version, count in mix:
        vulns = []
        for _ in range(count):
            serial += 1
            vulns.append(
                {
                    "id": f"PYSEC-2026-{serial:04d}",
                    "fix_versions": ["9.9.9"],
                    "description": f"{name} の説明文（本文には載らない）{serial}",
                }
            )
        deps.append({"name": name, "version": version, "vulns": vulns})
    return {"dependencies": deps, "fixes": []}


def _npm_audit_payload(mix) -> dict:
    vulnerabilities, serial = {}, 0
    for name, _version, count in mix:
        via = []
        for _ in range(count):
            serial += 1
            via.append(
                {
                    "source": 1000 + serial,
                    "name": name,
                    "title": f"{name} の title（本文には載らない）",
                    "url": f"https://github.com/advisories/GHSA-npm{serial:02d}-aaaa-bbbb",
                    "severity": "high",
                }
            )
        vulnerabilities[name] = {
            "name": name,
            "severity": "high",
            "via": via,
            "nodes": [f"node_modules/{name}"],
            "fixAvailable": {"name": name, "version": "9.9.9", "isSemVerMajor": False},
        }
    return {"auditReportVersion": 2, "vulnerabilities": vulnerabilities}


def _cargo_audit_payload(mix) -> dict:
    entries, serial = [], 0
    for name, version, count in mix:
        for _ in range(count):
            serial += 1
            entries.append(
                {
                    "advisory": {
                        "id": f"RUSTSEC-2026-{serial:04d}",
                        "package": name,
                        "title": f"{name} の title（本文には載らない）",
                        "aliases": [],
                        "url": f"https://example.invalid/{name}",
                    },
                    "versions": {"patched": [">=9.9.9"], "unaffected": []},
                    "package": {"name": name, "version": version},
                }
            )
    return {"vulnerabilities": {"found": True, "count": len(entries), "list": entries}, "warnings": {}}


@pytest.fixture
def measured(tmp_path: Path) -> dict:
    """実測 54 advisory / 13 component@version を写した 3 ツールの出力と repo root。"""
    root = tmp_path / "repo"
    lock = root / "desktop" / "package-lock.json"
    lock.parent.mkdir(parents=True)
    lock.write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {f"node_modules/{name}": {"version": version} for name, version, _ in MEASURED_NPM},
            }
        ),
        encoding="utf-8",
    )
    paths: dict[str, Path] = {}
    for key, payload in (
        ("pip-audit", _pip_audit_payload(MEASURED_PYPI)),
        ("npm-desktop", _npm_audit_payload(MEASURED_NPM)),
        ("cargo-audit", _cargo_audit_payload(MEASURED_CARGO)),
    ):
        path = tmp_path / f"{key}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths[key] = path
    return {"root": root, **paths}


def _measured_kwargs(measured: dict) -> dict:
    """``report`` と ``collect`` に共通の走査入力（source の形はここ 1 箇所で持つ）。"""
    return {
        "pip_audit": [measured["pip-audit"]],
        "npm_audit": [("desktop", measured["npm-desktop"])],
        "cargo_audit": measured["cargo-audit"],
        "repo_root": measured["root"],
    }


def _report_measured(dep_scan, measured: dict) -> int:
    return dep_scan.report(file_issues=True, **_measured_kwargs(measured))


def _measured_findings(dep_scan, measured: dict) -> list:
    return dep_scan.collect(**_measured_kwargs(measured))


def _rolling_body(dep_scan, keys) -> str:
    """前回の run が残した本文（rolling マーカー＋鍵一覧）。"""
    return f"（前回の本文）\n\n{dep_scan.ROLLING_MARKER}\n<!-- dep-scan-keys: {' '.join(keys)} -->"


def _body_keys(body: str) -> set[str]:
    match = _KEYS_LINE.search(body)
    assert match, "本文に dep-scan-keys が無い"
    return set(match.group("keys").split())


def _section_rows(body: str, ecosystem: str) -> list[str]:
    lines = body.splitlines()
    rows = []
    for line in lines[lines.index(f"## {ecosystem}") + 1 :]:
        if line.startswith("## "):
            break
        if line.startswith("| `") or line.startswith("| …"):
            rows.append(line)
    return rows


#: ``gh issue list --json author`` が workflow の bot について返す形（#2137）。
_BOT_AUTHOR = {"login": "app/github-actions", "is_bot": True}


def _gh_stub(
    dep_scan,
    monkeypatch,
    *,
    existing_bodies: list[str],
    states: list[str] | None = None,
    numbers: list[int] | None = None,
    titles: list[str] | None = None,
    authors: list[dict] | None = None,
    calls: list[list[str]] | None = None,
    bodies: list[tuple[str, str]] | None = None,
):
    """``gh`` を捕まえる。``existing_bodies`` が ``issue list`` の返す本文。

    ``titles`` / ``authors`` の既定は workflow の bot が立てた rolling Issue の形（#2137）。
    ``calls`` には argv をそのまま積む。``bodies`` を渡すと ``--body-file`` の中身を
    ``(サブコマンド, 本文)`` で積む（本文は gh に渡す瞬間にしか存在しない）。
    """
    issues = [
        {"number": number, "state": state, "title": title, "author": author, "body": body}
        for number, state, title, author, body in zip(
            numbers if numbers is not None else range(1, len(existing_bodies) + 1),
            states if states is not None else ["OPEN"] * len(existing_bodies),
            titles if titles is not None else [dep_scan.ROLLING_TITLE] * len(existing_bodies),
            authors if authors is not None else [_BOT_AUTHOR] * len(existing_bodies),
            existing_bodies,
            strict=True,
        )
    ]

    def fake(args: list[str]) -> str:
        if calls is not None:
            calls.append(args)
        if bodies is not None and "--body-file" in args:
            bodies.append((args[1], Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")))
        if args[:2] == ["issue", "list"]:
            return json.dumps(issues)
        if args[:2] == ["issue", "create"]:
            return "https://github.com/stellar-aiz/doggies/issues/4242\n"
        return ""

    monkeypatch.setattr(dep_scan, "_run_gh", fake)


def test_ac4_first_run_creates_one_rolling_issue_without_a_comment(dep_scan, monkeypatch, measured, capsys):
    """#2134 AC-1 / AC-4: rolling Issue が 1 本も無ければ作る。作成時はコメントしない。"""
    calls: list[list[str]] = []
    bodies: list[tuple[str, str]] = []
    _gh_stub(dep_scan, monkeypatch, existing_bodies=[], calls=calls, bodies=bodies)

    assert _report_measured(dep_scan, measured) == 0

    created = [c for c in calls if c[:2] == ["issue", "create"]]
    assert len(created) == 1
    assert not [c for c in calls if c[:2] == ["issue", "comment"]]
    assert created[0][created[0].index("--title") + 1] == dep_scan.ROLLING_TITLE
    # 新しいラベルを作らない（repo に無いラベルを指定すると gh が失敗する）。
    labels = [created[0][i + 1] for i, token in enumerate(created[0]) if token == "--label"]
    assert labels == ["dependencies", "system"]
    assert dep_scan.ISSUE_LABELS == ("dependencies", "system")

    body = bodies[0][1]
    # 実測の内訳がそのまま集計に出る（13 component@version / 54 advisory）。
    assert "| pypi | 9 | 48 |" in body
    assert "| npm | 2 | 3 |" in body
    assert "| cargo | 2 | 3 |" in body
    assert "| **合計** | **13** | **54** |" in body
    assert len(_body_keys(body)) == 54
    assert "Issue #4242 を 作成。" in capsys.readouterr().out


def test_ac4_unchanged_keys_touch_neither_body_nor_comment(dep_scan, monkeypatch, measured, caplog, capsys):
    """#2134 AC-2: 鍵集合が同一なら本文もコメントも触らず、log に「変化なし」と番号を残す。"""
    findings = _measured_findings(dep_scan, measured)
    calls: list[list[str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, [f.key for f in findings])],
        numbers=[77],
        calls=calls,
    )

    with caplog.at_level(logging.INFO, logger="dep_scan"):
        assert _report_measured(dep_scan, measured) == 0

    assert [c[:2] for c in calls] == [["issue", "list"]]
    assert "変化なし" in caplog.text
    assert "#77" in caplog.text
    assert "Issue #77 を 変化なし。" in capsys.readouterr().out


def test_ac4_changed_keys_edit_the_body_and_comment_added_and_resolved(dep_scan, monkeypatch, measured, capsys):
    """#2134 AC-3: 新規 2 / 解消 1 なら本文を 1 回置換し、変化を 1 回コメントする。"""
    keys = sorted(f.key for f in _measured_findings(dep_scan, measured))
    previous = keys[2:] + ["pypi/gone@1.0/PYSEC-2020-0001"]
    calls: list[list[str]] = []
    bodies: list[tuple[str, str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, previous)],
        numbers=[88],
        calls=calls,
        bodies=bodies,
    )

    assert _report_measured(dep_scan, measured) == 0

    assert [c[:2] for c in calls] == [["issue", "list"], ["issue", "edit"], ["issue", "comment"]]
    assert calls[1][:3] == ["issue", "edit", "88"]
    assert _body_keys(dict(bodies)["edit"]) == set(keys)

    comment = dict(bodies)["comment"]
    assert "**新規 2 件**" in comment
    assert "**解消 1 件**" in comment
    for key in keys[:2]:
        assert f"- `{key}`" in comment
    assert "- `pypi/gone@1.0/PYSEC-2020-0001`" in comment

    out = capsys.readouterr().out
    assert "| **合計** | | | **54** | **2** | **1** |" in out
    assert "Issue #88 を 更新。" in out


def test_ac4_zero_findings_close_the_open_rolling_issue(dep_scan, monkeypatch, tmp_path, capsys):
    """#2134 AC-4: 0 件になったら本文を 0 件に更新し、解消をコメントして close する。"""
    previous = ["pypi/click@8.3.2/PYSEC-2026-2132", "cargo/quick-xml@0.39.4/RUSTSEC-2026-0195"]
    calls: list[list[str]] = []
    bodies: list[tuple[str, str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, previous)],
        numbers=[90],
        calls=calls,
        bodies=bodies,
    )
    empty = tmp_path / "pip-audit.json"
    empty.write_text(json.dumps({"dependencies": [], "fixes": []}), encoding="utf-8")

    exit_code = dep_scan.report(pip_audit=[empty], npm_audit=[], cargo_audit=None, file_issues=True, repo_root=tmp_path)

    assert exit_code == 0
    assert [c[:2] for c in calls] == [
        ["issue", "list"],
        ["issue", "edit"],
        ["issue", "comment"],
        ["issue", "close"],
    ]
    assert calls[-1] == ["issue", "close", "90"]
    body = dict(bodies)["edit"]
    assert "現在の発見は **0 件**。" in body
    assert _body_keys(body) == set()
    assert "**解消 2 件**" in dict(bodies)["comment"]
    assert "Issue #90 を close。" in capsys.readouterr().out


def test_ac4_closed_rolling_issue_is_reopened_then_updated_and_commented(dep_scan, monkeypatch, measured, capsys):
    """#2134 AC-4: closed しか無ければ開き直し、そのあと本文更新と新規一覧のコメント。"""
    calls: list[list[str]] = []
    bodies: list[tuple[str, str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, [])],
        states=["CLOSED"],
        numbers=[91],
        calls=calls,
        bodies=bodies,
    )

    assert _report_measured(dep_scan, measured) == 0

    assert [c[:2] for c in calls] == [
        ["issue", "list"],
        ["issue", "reopen"],
        ["issue", "edit"],
        ["issue", "comment"],
    ]
    assert calls[1] == ["issue", "reopen", "91"]
    comment = dict(bodies)["comment"]
    assert "**新規 54 件**" in comment
    assert "解消" not in comment
    assert "Issue #91 を reopen。" in capsys.readouterr().out


def test_ac4_multiple_open_rolling_issues_use_the_lowest_and_warn(dep_scan, monkeypatch, measured, caplog):
    """#2134 AC-5: open が複数なら番号最小だけを使い、残りは log に残して触らない。exit 0。"""
    calls: list[list[str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, []), _rolling_body(dep_scan, [])],
        numbers=[34, 12],
        calls=calls,
    )

    with caplog.at_level(logging.INFO, logger="dep_scan"):
        assert _report_measured(dep_scan, measured) == 0

    touched = [c for c in calls if c[:2] != ["issue", "list"]]
    assert touched, "番号最小の 1 本は更新されなければならない"
    assert all("12" in c for c in touched)
    assert not any("34" in c for c in touched)
    assert "#34 は触らない" in caplog.text
    assert "使うのは #12" in caplog.text


def test_ac4_same_advisory_twice_in_one_run_is_folded(dep_scan, caplog):
    payload = {
        "dependencies": [
            {
                "name": "idna",
                "version": "3.11",
                "vulns": [
                    {"id": "PYSEC-2026-215", "fix_versions": ["3.15"], "description": "a"},
                    {"id": "PYSEC-2026-215", "fix_versions": ["3.15"], "description": "a（別の説明）"},
                ],
            }
        ]
    }
    with caplog.at_level(logging.INFO, logger="dep_scan"):
        folded = dep_scan.dedupe(dep_scan.normalize_pip_audit(payload, _source(dep_scan, "pypi")))
    assert len(folded) == 1
    assert "重複を畳んだ" in caplog.text


# --- AC-5: exit code ------------------------------------------------------------


def test_ac5_findings_do_not_turn_the_run_red(dep_scan, monkeypatch, tool_outputs, repo_root_with_lock):
    """発見 ≠ 失敗（意思決定 2）。起票まで通れば exit 0。"""
    _gh_stub(dep_scan, monkeypatch, existing_bodies=[])
    assert (
        dep_scan.report(
            pip_audit=[tool_outputs["pip-audit"]],
            npm_audit=[("desktop", tool_outputs["npm-desktop"])],
            cargo_audit=tool_outputs["cargo-audit"],
            file_issues=True,
            repo_root=repo_root_with_lock,
        )
        == 0
    )


def test_ac5_zero_findings_without_a_rolling_issue_creates_nothing(dep_scan, tmp_path, monkeypatch, caplog):
    """#2134 AC-4: 0 件でも rolling Issue は探すが、無ければ何も作らない。

    #2132 ではここが「finding 0 件なら gh を 1 度も呼ばない」だった。その理由は
    ``existing_keys()`` が既存 Issue 1000 件ぶんの本文を空振りで引くのを避けることで、
    当の関数は #2134 で消えた。0 件になったら close する（#2134 AC-4）には rolling Issue
    を探しに行くしかないので、守る契約を「探すが、作りはしない」へ改めた。
    """
    calls: list[list[str]] = []
    _gh_stub(dep_scan, monkeypatch, existing_bodies=[], calls=calls)
    empty = tmp_path / "pip-audit.json"
    empty.write_text(json.dumps({"dependencies": [], "fixes": []}), encoding="utf-8")

    with caplog.at_level(logging.INFO, logger="dep_scan"):
        exit_code = dep_scan.report(
            pip_audit=[empty], npm_audit=[], cargo_audit=None, file_issues=True, repo_root=tmp_path
        )

    assert exit_code == 0
    assert [c[:2] for c in calls] == [["issue", "list"]]
    assert "GitHub には何も作らない" in caplog.text


def test_ac5_unreadable_tool_json_is_a_failure_naming_the_tool(dep_scan, monkeypatch, tmp_path, caplog):
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    pypi = Path(args[args.index("--pip-audit-dir") + 1])
    broken = pypi / "requirements-1.json"
    broken.write_text("<!DOCTYPE html><html>proxy error</html>", encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        exit_code = dep_scan.main(args)
    assert exit_code == 1
    assert "pip-audit" in caplog.text
    assert str(broken) in caplog.text


def test_ac5_missing_tool_output_is_a_failure(dep_scan, monkeypatch, tmp_path, caplog):
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    args[args.index("--cargo-audit") + 1] = str(tmp_path / "absent.json")
    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        exit_code = dep_scan.main(args)
    assert exit_code == 1
    assert "cargo audit" in caplog.text


def test_ac5_github_api_failure_is_a_failure_naming_the_call(dep_scan, monkeypatch, tmp_path, caplog):
    def fake(args: list[str]) -> str:
        if args[:2] == ["issue", "list"]:
            return "[]"
        raise dep_scan.DepScanError("gh が失敗した: gh issue create (exit 1) could not add label")

    monkeypatch.setattr(dep_scan, "_run_gh", fake)
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    pypi = Path(args[args.index("--pip-audit-dir") + 1])
    (pypi / "requirements-1.json").write_text(json.dumps(PIP_AUDIT_JSON), encoding="utf-8")
    args.append("--file-issues")
    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        exit_code = dep_scan.main(args)
    assert exit_code == 1
    assert "issue create" in caplog.text


def test_ac5_issue_edit_failure_is_a_failure_naming_the_call(dep_scan, monkeypatch, tmp_path, caplog):
    """#2134 AC-7: create 以外（edit / comment / close / reopen）の失敗も赤くし、名前を残す。"""
    existing = {
        "number": 7,
        "state": "OPEN",
        "title": dep_scan.ROLLING_TITLE,
        "author": _BOT_AUTHOR,
        "body": _rolling_body(dep_scan, []),
    }

    def fake(args: list[str]) -> str:
        if args[:2] == ["issue", "list"]:
            return json.dumps([existing])
        raise dep_scan.DepScanError(f"gh が失敗した: gh {' '.join(args[:2])} (exit 1) not found")

    monkeypatch.setattr(dep_scan, "_run_gh", fake)
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    pypi = Path(args[args.index("--pip-audit-dir") + 1])
    (pypi / "requirements-1.json").write_text(json.dumps(PIP_AUDIT_JSON), encoding="utf-8")
    args.append("--file-issues")
    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        exit_code = dep_scan.main(args)
    assert exit_code == 1
    assert "issue edit" in caplog.text


def test_ac5_dry_run_does_not_touch_github(dep_scan, monkeypatch, tool_outputs, repo_root_with_lock, capsys):
    def fake(args: list[str]) -> str:  # pragma: no cover - 呼ばれたら失敗
        raise AssertionError(f"dry-run で gh を呼んだ: {args}")

    monkeypatch.setattr(dep_scan, "_run_gh", fake)
    exit_code = dep_scan.report(
        pip_audit=[tool_outputs["pip-audit"]],
        npm_audit=[],
        cargo_audit=None,
        file_issues=False,
        repo_root=repo_root_with_lock,
    )
    assert exit_code == 0
    assert "dry-run（`--file-issues` 無し）のため起票 0" in capsys.readouterr().out


# --- AC-6: 描画 ------------------------------------------------------------------


def test_ac6_body_renders_four_columns_without_descriptions(dep_scan, measured):
    """#2134 AC-1 / 意思決定 3: 列は 4 つ、説明文は載せない、並びは決定論。"""
    findings = _measured_findings(dep_scan, measured)
    body = dep_scan.render_issue_body(findings, "RUN", now=_NOW)

    header = "| component@version | advisory | severity | 修正版 |"
    assert body.count(header) == 3, "ecosystem ごとに 1 つの表"
    # 説明は advisory の URL で辿れる。本文には 1 行も載せない。
    assert "説明文" not in body
    assert "の title" not in body
    # 並びは ecosystem（SOURCES の順）→ name → version → advisory id。
    assert body.index("## pypi") < body.index("## npm") < body.index("## cargo")
    rows = _section_rows(body, "pypi")
    assert rows == sorted(rows)
    assert rows[0].startswith("| `aiohttp@3.12.0` | [PYSEC-2026-0001](")
    assert "| `high` |" in _section_rows(body, "npm")[0]
    # severity を持たないツールの行は「無い」と書く（unknown へ丸めない）。
    assert "| （ツール出力に無い） |" in rows[0]


def test_ac6_body_ends_with_the_rolling_marker_and_the_key_list(dep_scan, measured):
    """#2134 AC-1: 末尾は rolling マーカーと鍵一覧。変化検出はこの鍵一覧だけを読む。"""
    findings = _measured_findings(dep_scan, measured)
    body = dep_scan.render_issue_body(findings, "RUN", now=_NOW)

    lines = body.rstrip("\n").splitlines()
    assert lines[-2] == dep_scan.ROLLING_MARKER == "<!-- dep-scan: rolling -->"
    assert _body_keys(body) == {f.key for f in findings}
    assert len(_body_keys(body)) == 54
    assert "| 実行日時 | 2026-09-14 06:23 UTC |" in body
    assert "| run | RUN |" in body


def test_ac6_body_guidance_says_closing_does_not_stop_the_scan(dep_scan):
    """#2134 AC-1 / 意思決定 2: won't-fix は close では表せないことを本文で言う。"""
    body = dep_scan.render_issue_body([], "RUN", now=_NOW)
    assert "gen_sbom.py --refresh-licenses" in body
    assert "close しても、発見が残っていれば次回の run が開き直す" in body
    assert "ignore リスト" in body
    assert "現在の発見は **0 件**。" in body


def test_ac6_no_fix_available_says_so(dep_scan):
    finding = dep_scan.Finding(
        source_id="pypi",
        ecosystem="pypi",
        name="lonely",
        version="1.0",
        lockfile="uv.lock",
        advisory="PYSEC-0000-0",
    )
    assert "| 修正版なし |" in finding.row
    assert "| `PYSEC-0000-0` |" in finding.row, "URL が導けない advisory はリンクにしない"


def test_ac6_oversized_body_is_folded_per_ecosystem_and_logged(dep_scan, caplog):
    """#2134 AC-6: 60000 文字を超えたら ecosystem ごとに末尾行を畳む。鍵一覧は畳まない。"""
    findings = [
        dep_scan.Finding(
            source_id=source_id,
            ecosystem=ecosystem,
            name=f"{ecosystem}-pkg-{i:04d}",
            version="1.0.0",
            lockfile="lock",
            advisory=f"GHSA-{ecosystem}{i:04d}-aaaa-bbbb",
            url=f"https://example.invalid/{ecosystem}/{i:04d}",
            severity="high",
            fix_versions=("9.9.9",),
        )
        for source_id, ecosystem in (("pypi", "pypi"), ("desktop", "npm"), ("desktop-tauri", "cargo"))
        for i in range(300)
    ]
    with caplog.at_level(logging.WARNING, logger="dep_scan"):
        body = dep_scan.render_issue_body(findings, "RUN", now=_NOW)

    assert len(body) < 65536, "GitHub の本文上限に収まらない"
    for ecosystem in ("pypi", "npm", "cargo"):
        last = _section_rows(body, ecosystem)[-1]
        assert re.fullmatch(r"\| …他 \d+ 件（run の log 参照） \| \| \| \|", last), last
        assert f"{ecosystem} の" in caplog.text
    assert "畳んだ" in caplog.text
    # 鍵一覧は畳まない。畳むと次回の run が「解消した」と誤判定して嘘のコメントを飛ばす。
    assert len(_body_keys(body)) == 900


def test_ac6_summary_columns_are_count_added_resolved(dep_scan, monkeypatch, measured, capsys):
    """#2134 AC-7: step summary の列は「件数 / 新規 / 解消」、末尾に Issue の操作 1 行。"""
    _gh_stub(dep_scan, monkeypatch, existing_bodies=[])
    assert _report_measured(dep_scan, measured) == 0

    out = capsys.readouterr().out
    assert "| source | ecosystem | lockfile | 件数 | 新規 | 解消 |" in out
    # 解消した鍵はどの lockfile 由来か判らないので source 行では「—」。合計行にだけ出す。
    assert "| pypi | pypi | `uv.lock` | 48 | 48 | — |" in out
    assert "| **合計** | | | **54** | **54** | **0** |" in out
    assert "Issue #4242 を 作成。" in out


def test_ac1_2173_the_summary_survives_a_non_utf8_stdout(dep_scan, monkeypatch):
    """#2173 AC-1: stdout の encoding が cp1252 でも要約が出せる。 # [LOGIC]

    Windows の既定 stdout は cp1252 で、日本語の要約をそのまま ``write()`` すると
    ``UnicodeEncodeError`` で落ちる。同じ関数を写した ``gen_sbom.py`` 側は #2159 で
    バイト列書き込みに直したが、``dep_scan.py`` は ubuntu レッグでしか走らないため
    この穴が露見せず残っていた（#2173）。
    """
    import io
    import sys

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    text = dep_scan.render_summary({}, result=None)
    dep_scan._emit_summary(text)
    assert text.encode("utf-8") == raw.getvalue()


def test_ac1_2173_the_summary_also_goes_to_the_step_summary(dep_scan, monkeypatch, tmp_path):
    """#2173 AC-1: ``GITHUB_STEP_SUMMARY`` にも同じ内容が UTF-8 で append される。 # [LOGIC]"""
    target = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))
    text = dep_scan.render_summary({}, result=None)
    dep_scan._emit_summary(text)
    assert target.read_text(encoding="utf-8") == text


# --- AC-7: workflow の契約 --------------------------------------------------------


def test_ac7_schedule_is_weekly_and_off_the_hour(workflow):
    schedules = workflow["on"]["schedule"]
    assert len(schedules) == 1
    minute, _hour, day_of_month, month, day_of_week = schedules[0]["cron"].split()
    assert (day_of_month, month) == ("*", "*")
    assert day_of_week != "*", "週 1 でなければならない"
    assert minute != "0", "正時は GitHub 側が混み遅延するので外す"


def test_ac7_dispatch_input_defaults_to_dry_run(workflow):
    file_issues = workflow["on"]["workflow_dispatch"]["inputs"]["file_issues"]
    assert file_issues["type"] == "boolean"
    assert file_issues["default"] is False


def test_ac7_pull_request_is_self_check_only_and_no_push(workflow):
    assert workflow["on"]["pull_request"]["paths"] == [".github/workflows/dep-scan.yml"]
    assert "push" not in workflow["on"], "検査対象は外部 advisory DB で main の commit と相関しない"


def test_ac7_permissions_are_declared_narrowly(workflow):
    assert workflow["jobs"]["scan"]["permissions"] == {"contents": "read", "issues": "write"}
    assert workflow["permissions"] == {"contents": "read"}


def test_ac7_notify_job_follows_the_repo_pattern(workflow):
    notify = workflow["jobs"]["notify"]
    assert notify["needs"] == ["scan"]
    assert notify["if"] == "failure() && github.event_name != 'pull_request'"
    assert any(step.get("uses") == "./.github/actions/notify-slack-failure" for step in notify["steps"])


def test_ac7_issues_are_filed_only_on_schedule_or_explicit_dispatch(workflow):
    step = next(s for s in workflow["jobs"]["scan"]["steps"] if s.get("name", "").startswith("Report"))
    condition = step["env"]["FILE_ISSUES"]
    assert "github.event_name == 'schedule'" in condition
    assert "github.event.inputs.file_issues == 'true'" in condition
    assert "--file-issues" in step["run"]


def test_ac7_audit_exit_codes_are_swallowed_so_findings_do_not_turn_red(workflow):
    audits = [s for s in workflow["jobs"]["scan"]["steps"] if s.get("name", "").startswith("Audit ")]
    assert len(audits) == 3
    assert all("|| true" in step["run"] for step in audits)


# --- #2137: マーカーを引用しただけの Issue を rolling と見なさない -----------------------------

_HUMAN_AUTHOR = {"login": "someone-human", "is_bot": False}
_DEPENDABOT_AUTHOR = {"login": "app/dependabot", "is_bot": True}
_OTHER_TITLE = "fix(system): 仕様 Issue（マーカーを引用した）"


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
@pytest.mark.parametrize(
    ("title", "author", "failed"),
    [
        pytest.param(None, _HUMAN_AUTHOR, "author", id="ac1-human-author"),
        pytest.param(_OTHER_TITLE, _BOT_AUTHOR, "title", id="ac2-other-title"),
        pytest.param(None, _DEPENDABOT_AUTHOR, "author", id="ac3-other-bot"),
        pytest.param(_OTHER_TITLE, _HUMAN_AUTHOR, "title / author", id="both"),
    ],
)
def test_2137_marker_without_rolling_title_or_author_is_not_rolling(
    dep_scan, monkeypatch, measured, caplog, title, author, failed, state
):
    """#2137 AC-1〜AC-4: マーカーがあっても題か author が違えば rolling と見なさず、触らない。

    finding があるので新規作成になり、外した Issue には reopen / edit / comment / close を呼ばない。
    warning には番号と満たさなかった条件の名前だけが出て、値（題・login）は出ない。exit 0。
    """
    calls: list[list[str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, [])],
        states=[state],
        numbers=[2134],
        titles=[title if title is not None else dep_scan.ROLLING_TITLE],
        authors=[author],
        calls=calls,
    )

    with caplog.at_level(logging.INFO, logger="dep_scan"):
        assert _report_measured(dep_scan, measured) == 0

    assert [c[:2] for c in calls] == [["issue", "list"], ["issue", "create"]]
    assert not [c for c in calls if "2134" in c]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert f"#2134 は rolling マーカーを持つが {failed} が一致しないので、rolling と見なさず触らない" in warnings
    for value in (_OTHER_TITLE, dep_scan.ROLLING_TITLE, author["login"]):
        assert value not in caplog.text


def test_2137_real_rolling_issue_wins_over_a_closed_human_issue_quoting_the_marker(
    dep_scan, monkeypatch, measured, caplog
):
    """#2137 AC-5（#2134 の再現）: 人の closed Issue #2134 がマーカーと題を引用していても、
    番号最小の closed として開き直さず、3 条件を満たす #2138 を使う。"""
    calls: list[list[str]] = []
    _gh_stub(
        dep_scan,
        monkeypatch,
        existing_bodies=[_rolling_body(dep_scan, []), _rolling_body(dep_scan, [])],
        states=["CLOSED", "CLOSED"],
        numbers=[2134, 2138],
        authors=[_HUMAN_AUTHOR, _BOT_AUTHOR],
        calls=calls,
    )

    with caplog.at_level(logging.INFO, logger="dep_scan"):
        assert _report_measured(dep_scan, measured) == 0

    assert [c[:3] for c in calls[1:]] == [
        ["issue", "reopen", "2138"],
        ["issue", "edit", "2138"],
        ["issue", "comment", "2138"],
    ]
    assert not [c for c in calls if "2134" in c]
    assert "rolling Issue を 1 件見つけた（open [] / closed [2138]）" in caplog.text
    assert "#2134 は rolling マーカーを持つが author が一致しない" in caplog.text


def test_2137_issue_list_asks_for_title_and_author_in_one_call(dep_scan, monkeypatch, measured):
    """#2137 AC-7: 判定に要る title / author は ``gh issue list`` 1 回の ``--json`` で取る。"""
    calls: list[list[str]] = []
    _gh_stub(dep_scan, monkeypatch, existing_bodies=[_rolling_body(dep_scan, [])], calls=calls)

    assert _report_measured(dep_scan, measured) == 0

    listed = [c for c in calls if c[:2] == ["issue", "list"]]
    assert len(listed) == 1
    fields = set(listed[0][listed[0].index("--json") + 1].split(","))
    assert {"number", "state", "title", "body", "author"} <= fields
    # gh issue list での綴り。REST の ``github-actions[bot]`` ではない（意思決定 2 でテストに固定）。
    assert dep_scan.ROLLING_AUTHOR == _BOT_AUTHOR["login"] == "app/github-actions"


# --- #2297: 同名の版違いを分けて pip-audit に渡す ------------------------------------


def _names(path: Path) -> list[str]:
    return [line.partition("==")[0] for line in path.read_text(encoding="utf-8").splitlines()]


def test_2297_ac1_same_name_versions_go_to_separate_files(dep_scan, tmp_path, monkeypatch):
    """pip-audit は 1 ファイルに同名が 2 行あると走査せずに終了する。どのファイルでも同名は 1 行。"""
    lines = ["onnxruntime==1.20.1", "numpy==2.3.0", "onnxruntime==1.26.0"]
    monkeypatch.setattr(dep_scan, "shipped_python_requirements", lambda: lines)

    paths = dep_scan.emit_requirements(tmp_path / "pypi")

    assert [p.name for p in paths] == ["requirements-1.txt", "requirements-2.txt"]
    for path in paths:
        assert len(_names(path)) == len(set(_names(path))), path.name
    emitted = [line for path in paths for line in path.read_text(encoding="utf-8").splitlines()]
    assert sorted(emitted) == sorted(lines)


def test_2297_ac2_split_files_together_equal_the_sbom_shipped_set(dep_scan, tmp_path):
    """分けても走査対象は SBOM の出荷集合そのもの（件数ではなく name@version の集合で見る）。"""
    shipped = _load("gen_sbom")._shipped_python_packages()[0]

    paths = dep_scan.emit_requirements(tmp_path / "pypi")

    emitted = [line.replace("==", "@") for path in paths for line in path.read_text(encoding="utf-8").splitlines()]
    assert set(emitted) == set(shipped)
    assert len(emitted) == len(shipped)
    for path in paths:
        assert len(_names(path)) == len(set(_names(path))), path.name


def test_2297_ac3_leftover_files_are_not_overwritten(dep_scan, tmp_path, caplog):
    """前回の残りを集計すると SBOM とずれる。上書きせずに失敗する。"""
    out = tmp_path / "pypi"
    out.mkdir()
    (out / "requirements-2.txt").write_text("old==1.0\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        exit_code = dep_scan.main(["emit-requirements", "--out-dir", str(out)])

    assert exit_code == 1
    assert "requirements-2.txt" in caplog.text
    assert (out / "requirements-2.txt").read_text(encoding="utf-8") == "old==1.0\n"
    assert not (out / "requirements-1.txt").exists()


def test_2297_ac5_findings_from_every_split_file_are_counted(dep_scan, tmp_path):
    out = tmp_path / "pypi"
    out.mkdir()
    for index, version in enumerate(("1.20.1", "1.26.0"), start=1):
        (out / f"requirements-{index}.txt").write_text(f"onnxruntime=={version}\n", encoding="utf-8")
        payload = _pip_audit_payload([("onnxruntime", version, 1)])
        (out / f"requirements-{index}.json").write_text(json.dumps(payload), encoding="utf-8")

    findings = dep_scan.collect(
        pip_audit=dep_scan.pip_audit_outputs(out), npm_audit=[], cargo_audit=None, repo_root=tmp_path
    )

    assert sorted((f.name, f.version) for f in findings) == [("onnxruntime", "1.20.1"), ("onnxruntime", "1.26.0")]


@pytest.mark.parametrize("case", ["empty-json", "missing-json", "no-requirements"])
def test_2297_ac6_a_split_file_without_readable_output_is_a_failure(dep_scan, monkeypatch, tmp_path, caplog, case):
    """走らなかった分割ファイルを「該当なし」と区別できなくしない。"""
    out = tmp_path / "pypi"
    out.mkdir()
    if case != "no-requirements":
        for index in (1, 2):
            (out / f"requirements-{index}.txt").write_text(f"pkg{index}==1.0\n", encoding="utf-8")
        (out / "requirements-1.json").write_text(json.dumps({"dependencies": [], "fixes": []}), encoding="utf-8")
    if case == "empty-json":
        (out / "requirements-2.json").write_text("", encoding="utf-8")

    args = _complete_report_args(dep_scan, monkeypatch, tmp_path, pip_audit_dir=out)
    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        exit_code = dep_scan.main(args)

    assert exit_code == 1
    assert "pip-audit" in caplog.text
    if case != "no-requirements":
        assert "requirements-2.json" in caplog.text


def test_2297_ac7_report_without_pip_audit_dir_is_an_error(dep_scan, capsys):
    """pypi を黙って飛ばさない。引数が無ければ起動の時点で止める。"""
    with pytest.raises(SystemExit) as exc:
        dep_scan.main(["report"])
    assert exc.value.code == 2
    assert "--pip-audit-dir" in capsys.readouterr().err


def test_2297_ac8_workflow_audits_each_split_file_and_reports_the_same_dir(workflow):
    steps = {step.get("name", ""): step for step in workflow["jobs"]["scan"]["steps"]}
    audit = next(step for name, step in steps.items() if name.startswith("Audit pypi"))["run"].replace('"', "")
    report = next(step for name, step in steps.items() if name.startswith("Report"))["run"].replace('"', "")

    match = re.search(r"emit-requirements --out-dir (\S+)", audit)
    assert match, audit
    out = match.group(1)
    assert f"for req in {out}/requirements-*.txt" in audit
    assert "-r $req" in audit
    assert "> ${req%.txt}.json || true" in audit
    assert f"--pip-audit-dir {out}" in report


# --- #2299: report は全 source の入力を要求する ---------------------------------


def _report_run(workflow: dict) -> str:
    return next(step["run"] for step in workflow["jobs"]["scan"]["steps"] if step.get("name", "").startswith("Report"))


def _assert_report_covers_sources(dep_scan, run: str) -> None:
    run = run.replace('"', "")
    provided = set()
    if "--pip-audit-dir " in run:
        provided.add(dep_scan.PYPI_SOURCE_ID)
    provided.update(
        source.id for source in dep_scan.SOURCES if source.ecosystem == "npm" and f"--npm-audit {source.id}=" in run
    )
    if "--cargo-audit " in run:
        provided.add(dep_scan.CARGO_SOURCE_ID)
    assert provided == {source.id for source in dep_scan.SOURCES}


def test_2299_ac1_missing_cargo_fails_before_reading_outputs(dep_scan, monkeypatch, tmp_path, caplog):
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    cargo = args.index("--cargo-audit")
    del args[cargo : cargo + 2]

    def unexpected_read(*_args, **_kwargs):
        raise AssertionError("入力欠落の検査より前にツール出力を読んだ")

    monkeypatch.setattr(dep_scan, "pip_audit_outputs", unexpected_read)
    monkeypatch.setattr(dep_scan, "_load_json", unexpected_read)
    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        assert dep_scan.main(args) == 1
    assert "desktop-tauri" in caplog.text


def test_2299_ac3_complete_inputs_are_aggregated_and_logged(dep_scan, monkeypatch, tmp_path, caplog, capsys):
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    expected = "走査した source: pypi, desktop, desktop-tauri"

    with caplog.at_level(logging.INFO, logger="dep_scan"):
        assert dep_scan.main(args) == 0

    assert caplog.messages.count(expected) == 1
    assert "| **合計** | | | **0** | **0** | **0** |" in capsys.readouterr().out


def test_2299_ac4_a_source_added_to_sources_is_required(dep_scan, monkeypatch, tmp_path, caplog):
    args = _complete_report_args(dep_scan, monkeypatch, tmp_path)
    added = dep_scan.Source(
        id="future-source",
        ecosystem="future",
        lockfile="future.lock",
        dev_included=False,
    )
    monkeypatch.setattr(dep_scan, "SOURCES", (*dep_scan.SOURCES, added))

    with caplog.at_level(logging.ERROR, logger="dep_scan"):
        assert dep_scan.main(args) == 1
    assert "future-source" in caplog.text


def test_2299_ac5_report_passes_every_source_input(dep_scan, workflow):
    _assert_report_covers_sources(dep_scan, _report_run(workflow))


@pytest.mark.parametrize(
    "fragment",
    [
        "--pip-audit-dir",
        '--npm-audit "desktop=',
        "--cargo-audit",
    ],
)
def test_2299_ac5_report_rejects_each_missing_source_input(dep_scan, workflow, fragment):
    run_without_one_input = "\n".join(line for line in _report_run(workflow).splitlines() if fragment not in line)
    with pytest.raises(AssertionError):
        _assert_report_covers_sources(dep_scan, run_without_one_input)
