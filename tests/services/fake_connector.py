"""テスト用の fake connector（#2495 PR2）。core のコードを足さずに、宣言の違う connector をいくつでも置ける。

entrypoint は標準ライブラリだけを使い、要求の ``args.text``（カードなら ``fallback``）で挙動を変える。
``settings.record`` があれば、受け取った要求・argv・env の名前・cwd をそのファイルへ 1 行ずつ追記する
（テストで受け渡しを検査するため。本物の connector は要求をファイルに書いてはいけない）。

``login`` / ``meeting_session``（#3506）は、要求の ``data_dir`` に置いたファイルで挙動を変える。
``login_mode`` の中身が ``cancel`` / ``nodep`` / ``slow`` / ``grandchild``（孫を残して待ち続ける。孫の pid を
``grandchild.pid`` に書く）。無ければ ``session.json`` を書いて成功する。``meeting_session`` は ``session.json`` を
返し、無ければ ``login_required``。``session_mode`` が ``missing`` なら session を付けずに成功し、``not_object`` なら
JSON のオブジェクトでない文字列を返す。

``fetch``（#151）は ``settings.plan`` が指す JSON で挙動を変える: ``raw`` を ``out_dir/threads.jsonl`` にそのまま書き、
``response`` を応答にする。``sleep`` / ``exit`` があれば、書いた後に待つ / その終了コードで終わる。
``mentions``（#177）も同じで、読むのは ``settings.mention_plan``、書くのは ``out_dir/mentions.jsonl``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ENTRYPOINT = r"""
import json
import os
import subprocess
import sys
import time

req = json.load(sys.stdin)
args = req["args"]
settings = req["settings"]
mode = args.get("text") or (args.get("card") or {}).get("fallback") or ""
if settings.get("record"):
    with open(settings["record"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"request": req, "argv": sys.argv, "env": sorted(os.environ), "cwd": os.getcwd()}) + "\n")


def reply(**fields):
    sys.stdout.write(json.dumps({"id": req["id"], **fields}))
    sys.stdout.flush()


def marker(name):
    path = os.path.join(req.get("data_dir", ""), name)
    return open(path, encoding="utf-8").read().strip() if os.path.exists(path) else ""


if req["operation"] == "login":
    login_mode = marker("login_mode")
    if login_mode == "cancel":
        reply(ok=False, error={"code": "cancelled", "message": "window closed"})
    elif login_mode == "nodep":
        reply(ok=False, error={"code": "dependency_missing", "message": "playwright is not installed"})
    elif login_mode == "grandchild":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open(os.path.join(req["data_dir"], "grandchild.pid"), "w", encoding="utf-8") as fh:
            fh.write(str(child.pid))
        time.sleep(60)
    else:
        if login_mode == "slow":
            time.sleep(1.5)
        with open(os.path.join(req["data_dir"], "session.json"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"cookies": [{"name": "SID", "value": "secret-cookie-value"}], "origins": []}))
        reply(ok=True, ref=None, message="signed in")
    sys.exit(0)
if req["operation"] == "meeting_session":
    session_mode = marker("session_mode")
    stored = marker("session.json")
    if session_mode == "missing":
        reply(ok=True, ref=None)
    elif session_mode == "not_object":
        reply(ok=True, ref=None, session="[1, 2]")
    elif not stored:
        reply(ok=False, error={"code": "login_required", "message": "not signed in"})
    else:
        reply(ok=True, ref=None, session=stored, message="session " + stored)
    sys.exit(0)


PULLS = {"fetch": ("plan", "threads.jsonl"), "mentions": ("mention_plan", "mentions.jsonl")}
if req["operation"] in PULLS:
    plan_key, file_name = PULLS[req["operation"]]
    with open(settings[plan_key], encoding="utf-8") as fh:
        plan = json.load(fh)
    if plan.get("raw") is not None:
        with open(os.path.join(args["out_dir"], file_name), "w", encoding="utf-8", newline="") as fh:
            fh.write(plan["raw"])
    time.sleep(plan.get("sleep", 0))
    reply(**plan["response"])
    sys.exit(plan.get("exit", 0))


if mode == "timeout":
    time.sleep(30)
elif mode == "crash":
    sys.stderr.write("boom " * 1000)
    sys.exit(3)
elif mode == "garbage":
    sys.stdout.write("not json")
elif mode == "huge":
    sys.stdout.write("x" * (2 * 1024 * 1024))
elif mode == "ok_then_fail":
    reply(ok=True, ref="r")
    sys.exit(1)
elif mode == "no_ref":
    reply(ok=True, ref=None)
elif mode == "wrong_id":
    sys.stdout.write(json.dumps({"id": "other", "ok": True, "ref": "r"}))
elif mode == "unknown_code":
    reply(ok=False, error={"code": "mystery", "message": "?"})
elif mode == "unsupported" or req["operation"] in settings.get("unsupported", "").split(","):
    reply(ok=False, error={"code": "unsupported", "message": "this service cannot do that"})
elif mode == "leak":
    token = settings.get("token", "")
    reply(ok=False, error={"code": "auth_failed", "message": "bad token " + token + " derived " + "A" * 40 + "\x07"})
elif mode == "grandchild":
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    reply(ok=True, ref="r")
else:
    reply(ok=True, ref=req["operation"] + "-ref", message="ok " + req["operation"])
"""


def manifest(
    name: str, settings: dict[str, Any], *, provides: list[str] | None = None, login: bool = False
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": name,
        "version": "0.1.0",
        "requires": {"doggies": ">=0.1", "connector_api": 1},
        "entrypoint": "connector.py",
        "provides": provides or ["notification"],
        "settings": settings,
    }
    if login:
        data["login"] = True
    return data


def install(
    root: Path, name: str, settings: dict[str, Any], *, provides: list[str] | None = None, login: bool = False
) -> Path:
    """``root``（``~/.doggies/connectors``）に ``name`` の fake connector を置く（git は使わない）。"""
    path = root / name
    path.mkdir(parents=True, exist_ok=True)
    (path / "connector.json").write_text(
        json.dumps(manifest(name, settings, provides=provides, login=login)), encoding="utf-8"
    )
    (path / "connector.py").write_text(ENTRYPOINT, encoding="utf-8")
    return path


def setting(layer: str, *, required: bool = True, secret: bool = False, type_: str = "string") -> dict[str, Any]:
    return {"type": type_, "layer": layer, "required": required, "secret": secret}
