"""テストが起動する子プロセス用: Windows の会話のロックの置き場を tmp に向ける（#201）。

製品は端末内の領域を Known Folder から引き、環境変数を読まない（プロセスごとに置き場が割れないため）。
そのため子プロセスの隔離は、テストだけが ``PYTHONPATH`` に足すこのファイルで行う（``tests/conftest.py``）。
"""

import os

_area = os.environ.get("DOGGIES_TEST_LOCAL_AREA")
if _area:
    from doggies.commands import session_lock

    session_lock._local_app_data = lambda: _area
