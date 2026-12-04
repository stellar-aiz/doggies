"""テスト用の Outlook のメール（``.msg``）を書く部品（#3526）。中身はすべて作り物。

olefile は複合ファイルを新しく書けないので、MS-CFB の版 3 の形を直接書く。

- ヘッダ 512 B: 署名・minor 0x003E・major 3・byte order 0xFFFE・セクタ 512 B（shift 9）・mini セクタ 64 B（shift 6）・
  mini stream の境 4096 B・DIFAT はヘッダの 109 枠だけ
- セクタの並び: ディレクトリ → MiniFAT → mini stream → 4096 B 以上のストリーム → FAT。鎖は ENDOFCHAIN で終わり、
  FAT のセクタは FATSECT、使わない項目は FREESECT
- ディレクトリ: 1 項目 128 B。子は §2.6.4 の比較順（名前の長さ → 大文字）の二分探索木で、中央で分けて平衡させ、
  完全でない木は最下段を赤にする（赤黒の規則を満たす）
- ``.msg``（MS-OXMSG）: 項目は ``__substg1.0_<ID><型>``、固定長の値は ``__properties_version1.0``（見出しは
  message が 32 B、埋め込みが 24 B、添付が 8 B、項目は 16 B）
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime

SECTOR = 512
MINI = 64
CUTOFF = 4096
FREESECT, ENDOFCHAIN, FATSECT, NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
_STORAGE, _STREAM, _ROOT = 1, 2, 5
_RED, _BLACK = 0, 1


@dataclass
class _Node:
    name: str
    kind: int
    data: bytes = b""
    kids: dict[str, _Node] = field(default_factory=dict)
    sid: int = 0
    start: int = ENDOFCHAIN
    left: int = NOSTREAM
    right: int = NOSTREAM
    child: int = NOSTREAM
    color: int = _BLACK


def _order(name: str) -> tuple[int, str]:
    return len(name), name.upper()


def _tree(nodes: list[_Node], depth: int, deepest: int, red: bool) -> int:
    """並んだ兄弟を平衡な二分探索木にし、根の sid を返す。"""
    if not nodes:
        return NOSTREAM
    middle = len(nodes) // 2
    node = nodes[middle]
    node.color = _RED if red and depth == deepest else _BLACK
    node.left = _tree(nodes[:middle], depth + 1, deepest, red)
    node.right = _tree(nodes[middle + 1 :], depth + 1, deepest, red)
    return node.sid


def _siblings(kids: list[_Node]) -> int:
    deepest = max(len(kids).bit_length() - 1, 0)
    perfect = len(kids) == (1 << (deepest + 1)) - 1
    return _tree(sorted(kids, key=lambda kid: _order(kid.name)), 0, deepest, not perfect)


def _chain(fat: list[int], start: int, count: int) -> None:
    for n in range(count):
        fat[start + n] = start + n + 1 if n + 1 < count else ENDOFCHAIN


def _entry(node: _Node) -> bytes:
    name = (node.name + "\0").encode("utf-16-le") if node.kind else b""
    return struct.pack(
        "<64sHBBIII16sIQQIQ", name, len(name), node.kind, node.color, node.left, node.right, node.child, b"", 0, 0, 0,
        node.start, len(node.data),
    )  # fmt: skip


def compound(streams: dict[str, bytes]) -> bytes:
    """``{"storage/stream": データ}`` から複合ファイルを作る。途中の storage は名前から作る。"""
    root = _Node("Root Entry", _ROOT)
    for path, data in streams.items():
        node = root
        *storages, name = path.split("/")
        for part in storages:
            node = node.kids.setdefault(part, _Node(part, _STORAGE))
        node.kids[name] = _Node(name, _STREAM, data)
    nodes, queue = [], [root]
    while queue:
        node = queue.pop(0)
        node.sid = len(nodes)
        nodes.append(node)
        queue += node.kids.values()
    for node in nodes:
        node.child = _siblings(list(node.kids.values()))
    small = [node for node in nodes if node.kind == _STREAM and 0 < len(node.data) < CUTOFF]
    large = [node for node in nodes if node.kind == _STREAM and len(node.data) >= CUTOFF]
    mini, minifat = b"", []
    for node in small:
        count = -(-len(node.data) // MINI)
        node.start = len(minifat)
        minifat += [len(minifat) + n + 1 if n + 1 < count else ENDOFCHAIN for n in range(count)]
        mini += node.data.ljust(count * MINI, b"\0")
    root.data = mini
    directory = b"".join(_entry(node) for node in nodes)
    blocks = [directory, b"".join(struct.pack("<I", n) for n in minifat), mini, *(node.data for node in large)]
    counts = [-(-len(block) // SECTOR) for block in blocks]
    used = sum(counts)
    fat_count = 1
    while fat_count * (SECTOR // 4) < used + fat_count:
        fat_count += 1
    assert fat_count <= 109, "DIFAT はヘッダの 109 枠だけ"
    fat = [FREESECT] * (fat_count * (SECTOR // 4))
    starts, at = [], 0
    for count in counts:
        starts.append(at if count else ENDOFCHAIN)
        _chain(fat, at, count)
        at += count
    for n in range(fat_count):
        fat[used + n] = FATSECT
    root.start = starts[2]
    for node, start in zip(large, starts[3:], strict=True):
        node.start = start
    directory = b"".join(_entry(node) for node in nodes)  # 先頭のセクタが決まってから書き直す
    blocks[0] = directory + b"".join(_entry(_Node("", 0)) for _ in range(counts[0] * 4 - len(nodes)))
    difat = [used + n for n in range(fat_count)] + [FREESECT] * (109 - fat_count)
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII", SIGNATURE, b"", 0x003E, 3, 0xFFFE, 9, 6, b"", 0, fat_count, starts[0], 0, CUTOFF,
        starts[1], counts[1], ENDOFCHAIN, 0,
    ) + struct.pack("<109I", *difat)  # fmt: skip
    body = b"".join(block.ljust(count * SECTOR, b"\0") for block, count in zip(blocks, counts, strict=True))
    return header + body + struct.pack(f"<{len(fat)}I", *fat)


def _tag(prop: int, kind: int) -> str:
    return f"__substg1.0_{prop:04X}{kind:04X}"


def _properties(head: bytes, fixed: dict[int, bytes]) -> bytes:
    """見出しと、固定長の項目（タグ 4 B・フラグ 4 B・値 8 B）。"""
    return head + b"".join(struct.pack("<II", tag, 0x6) + value.ljust(8, b"\0") for tag, value in fixed.items())


def _filetime(moment: datetime) -> bytes:
    delta = moment - datetime(1601, 1, 1, tzinfo=UTC)
    return struct.pack("<Q", (delta.days * 86_400 + delta.seconds) * 10_000_000 + delta.microseconds * 10)


@dataclass
class Attachment:
    name: str = ""
    data: bytes = b""
    embedded_subject: str | None = None  # 添付のメール（ATTACH_EMBEDDED_MSG）なら件名


def message(
    strings: dict[int, str],
    *,
    binaries: dict[int, bytes] | None = None,
    sent: datetime | None = None,
    codepage: int | None = None,
    attachments: tuple[Attachment, ...] = (),
) -> bytes:
    """``.msg`` を作る。``strings`` は項目の ID → 値。``codepage`` を渡すと文字列を PtypString8（001E）で書く。"""
    streams: dict[str, bytes] = {}

    def text(prefix: str, prop: int, value: str) -> None:
        if codepage is None:
            streams[prefix + _tag(prop, 0x001F)] = value.encode("utf-16-le")
        else:
            streams[prefix + _tag(prop, 0x001E)] = value.encode(f"cp{codepage}") + b"\0"

    fixed: dict[int, bytes] = {}
    if codepage is not None:
        fixed[0x3FFD0003] = struct.pack("<I", codepage)
    if sent is not None:
        fixed[0x00390040] = _filetime(sent)
    for prop, value in strings.items():
        text("", prop, value)
    for prop, value in (binaries or {}).items():
        streams[_tag(prop, 0x0102)] = value
    for n, attachment in enumerate(attachments):
        prefix = f"__attach_version1.0_#{n:08X}/"
        method = 5 if attachment.embedded_subject is not None else 1
        streams[prefix + "__properties_version1.0"] = _properties(bytes(8), {0x37050003: struct.pack("<I", method)})
        if attachment.embedded_subject is not None:
            inner = prefix + "__substg1.0_3701000D/"
            streams[inner + "__properties_version1.0"] = _properties(bytes(24), {})
            text(inner, 0x0037, attachment.embedded_subject)
        else:
            text(prefix, 0x3707, attachment.name)
            streams[prefix + _tag(0x3701, 0x0102)] = attachment.data
    head = struct.pack("<8sIIII8s", b"", 0, len(attachments), 0, len(attachments), b"")  # 次の宛先・添付の ID と数
    streams["__properties_version1.0"] = _properties(head, fixed)
    return compound(streams)
