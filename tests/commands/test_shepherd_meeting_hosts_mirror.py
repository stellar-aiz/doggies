"""desktop が写している「対応する会議のホスト名」が CLI とずれないことを固定する（#47）。

desktop の ``lib/meeting-url.ts`` は、「オンラインで参加」を押せるかを会議 URL のホスト名で決める。
実行時に CLI へ問い合わせると desktop 側に新しい依存が増えるため、ホスト名をソースへ写している。
写しはコメントでは守れないので、ここで機械的に照合する（``tests/test_standard_folders_mirror.py`` と同じ形）。

正本は CLI（``browser.MEETING_JOINERS`` の各クラスの ``HOSTS``）。食い違ったら **CLI に合わせて TS を直す**。
"""

from __future__ import annotations

import re
from pathlib import Path

from doggies.commands.shepherd.browser import MEETING_JOINERS

REPO_ROOT = Path(__file__).resolve().parents[2]
MIRROR = REPO_ROOT / "desktop" / "src" / "lib" / "meeting-url.ts"

_ARRAY = re.compile(r"export const SUPPORTED_MEETING_HOSTS = \[(.*?)\]", re.S)


def _cli_hosts() -> set[str]:
    return {host for cls in MEETING_JOINERS for host in cls.HOSTS}


def _mirrored_hosts() -> list[str]:
    match = _ARRAY.search(MIRROR.read_text(encoding="utf-8"))
    assert match, f"{MIRROR} に SUPPORTED_MEETING_HOSTS の配列が見つからない"
    return re.findall(r"""['"]([^'"]+)['"]""", match.group(1))


def test_desktop_mirror_matches_the_cli_hosts():
    """[LOGIC] AC-17: desktop の対応ホストの一覧は、CLI の参加処理が見るホスト名の集合と一致する。"""
    mirrored = _mirrored_hosts()
    assert len(mirrored) == len(set(mirrored)), f"desktop の一覧に重複がある: {mirrored}"
    assert set(mirrored) == _cli_hosts(), (
        "対応する会議のホスト名の写しがずれている。CLI（browser.MEETING_JOINERS の HOSTS）が正本なので、"
        "desktop/src/lib/meeting-url.ts の SUPPORTED_MEETING_HOSTS をそちらへ合わせること"
    )
