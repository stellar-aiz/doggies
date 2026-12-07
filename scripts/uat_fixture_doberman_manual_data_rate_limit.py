"""Seed a desktop project and optionally enable its offline Codex test double.

Run with the dedicated worktree venv. The optional startup hook activates only
inside the confined process for this exact fixture HOME and project.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import sys
import sysconfig
from contextlib import asynccontextmanager
from pathlib import Path

NAME = "20260101_doberman-manual-data-rate-limit"
FIXTURE = "doberman_manual_data_rate_limit"
HOOK = "zz_doggies_uat_manual_data_rate_limit.pth"


def install_double(home: Path) -> None:
    if Path.home().resolve() != home or Path.cwd().resolve() != home / "projects" / NAME:
        return
    from doggies.services import confinement

    if not confinement.is_confined():
        return
    from doggies.commands.doberman import data_tags
    from doggies.domain.common.ports import TurnResult
    from doggies.services.llm.backend.codex import _turn_failure

    started = 0
    ready = asyncio.Event()
    halted = asyncio.Event()
    original = data_tags.resolve

    class Backend:
        async def turn(self, prompt: str) -> TurnResult:
            nonlocal started
            started += 1
            if started == 1:
                await ready.wait()
                halted.set()
                raise _turn_failure("UAT mock HTTP 429", "responseTooManyFailedAttempts", {"httpStatusCode": 429})
            ready.set()
            await halted.wait()
            keys = re.search(r"返す項目: (.+)", prompt)
            assert keys is not None
            values = {"kind": "文書・報告書", "summary": "UAT の合成データ", "topic": "UAT", "short_name": "合成データ"}
            output = {key: values[key] for key in keys[1].split(", ")}
            return TurnResult(text="", session_id=FIXTURE, structured_output=output)

    @asynccontextmanager
    async def resolve(spec, *, ctx, backend_name):
        if backend_name == "codex":
            yield Backend()
        else:
            async with original(spec, ctx=ctx, backend_name=backend_name) as backend:
                yield backend

    data_tags.resolve = resolve


def seed(home: Path) -> Path:
    from uat_fixture_paths import fresh_project

    from doggies.commands.doberman.data_tags import CONCURRENCY
    from doggies.paths import user_config_dir

    project = fresh_project(home, NAME)
    settings = project / ".doggies" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"llm": {"backend": "codex"}, "doberman": {"auto_patrol": false}}\n', encoding="utf-8")
    folder = project / "2_Data" / "資料"
    folder.mkdir(parents=True)
    for index in range(CONCURRENCY + 2):
        (folder / f"{index:02}.md").write_text(f"# 合成データ {index}\n", encoding="utf-8")
    registry = user_config_dir(home) / "projects.json"
    document = json.loads(registry.read_text(encoding="utf-8"))
    if not any(Path(row["path"]).resolve() == project for row in document["projects"]):
        document["projects"].append({"path": str(project), "name": "Doberman 429 UAT"})
        registry.write_text(json.dumps(document, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest = home / f"{FIXTURE}.json"
    manifest.write_text(json.dumps({"project": str(project)}) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    from uat_fixture_paths import fixture_home

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--enable-mock", action="store_true")
    mode.add_argument("--disable-mock", action="store_true")
    args = parser.parse_args()
    home = fixture_home(args.home)
    manifest = home / f"{FIXTURE}.json"
    if args.enable_mock or args.disable_mock:
        worktree = Path(__file__).resolve().parents[1]
        project = home / "projects" / NAME
        mock = project / ".doggies" / "uat_codex_429.py"
        if (
            Path(sys.prefix).resolve() != worktree / ".venv"
            or not manifest.is_file()
            or not mock.resolve().is_relative_to(project)
        ):
            parser.error("use the provisioned worktree venv and fixture HOME")
        hook = Path(sysconfig.get_path("purelib")) / HOOK
        if args.enable_mock:
            shutil.copyfile(__file__, mock)
            hook.write_text(
                f"import runpy, pathlib; pathlib.Path.cwd().resolve() == pathlib.Path({str(project)!r}) "
                f"and runpy.run_path({str(mock)!r})['install_double'](pathlib.Path({str(home)!r}))\n",
                encoding="utf-8",
            )
        else:
            hook.unlink(missing_ok=True)
            mock.unlink(missing_ok=True)
    else:
        manifest = seed(home)
    print(json.dumps({"fixture": FIXTURE, "path": str(manifest)}))
