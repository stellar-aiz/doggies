"""公開された本人の全件目録をテストで読み取る。"""

import json
from pathlib import Path
from doggies.commands.index import shared


def rows(project: Path, type_name: str) -> list[tuple[str, dict]]:
    with shared.object_reader(project) as db:
        return [
            (path, dict(json.loads(props), id=key))
            for key, path, props in db.execute(
                "SELECT id,path,properties FROM _objects WHERE type=? ORDER BY properties ->> '$.date' DESC,path",
                (type_name,),
            )
        ]


def paths(project: Path, type_name: str) -> list[str]:
    """目次の行の場所（並びの順）。"""
    return [path for path, _ in rows(project, type_name)]


def row(project: Path, type_name: str, path: str) -> dict:
    """場所 ``path`` の行の値（``id`` と Property）。"""
    (found,) = [values for place, values in rows(project, type_name) if place == path]
    return found


def db(project: Path) -> Path:
    from doggies.commands.index import files

    return project / files.ROOT / files.owner_name() / files.DB_NAME


def simulate_host(monkeypatch):
    """偽の子だけを直接走らせるテストでも、子の完了時に親の公開処理を実行する。"""
    from doggies.commands.doberman import object_catalog
    from doggies.services import confinement

    refresh = object_catalog.refresh

    def publish(*args, **kwargs):
        with monkeypatch.context() as host:
            host.delenv(confinement.IN_CONTAINER_ENV, raising=False)
            return refresh(*args, **kwargs)

    monkeypatch.setattr(object_catalog, "refresh", publish)
