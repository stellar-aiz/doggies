"""Windows 配布版で Edge の操作に必要な遅延読み込みを接続せずに検証する。"""

import sys
from importlib.util import find_spec
from pathlib import Path

import websockets
from cdp_use import CDPClient

from doggies.commands.shepherd import edge_cdp, edge_page

assert callable(edge_cdp.edge_context)
client = CDPClient("ws://127.0.0.1:0")
page = edge_page.EdgePage(client, "smoke", lambda: [])
assert page.frames == []
assert callable(client.send.Runtime.evaluate)
assert callable(websockets.connect)
assert find_spec("playwright") is None
root = Path(sys.executable).parent
assert not (root / "_internal" / "playwright").exists()
assert not any(root.rglob("node.exe"))
