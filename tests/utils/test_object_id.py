"""Object の ID（主キー）の発行と形の検査（Issue #89 AC-1〜AC-3）。"""

import re
import uuid

import pytest

from doggies.domain.common.object_types import bundled_object_types
from doggies.utils.object_id import ALPHABET, new_id, prefix_of


def _decode(text: str) -> uuid.UUID:
    value = 0
    for char in text.split("_", 1)[1]:
        value = value * 32 + ALPHABET.index(char)
    return uuid.UUID(int=value)


def _encode(value: int) -> str:
    return "".join(ALPHABET[(value >> (5 * i)) & 31] for i in reversed(range(26)))


_SHAPE = re.compile(r"^(minutes|work|data|routine)_[0-9a-hjkmnp-tv-z]{26}$")


@pytest.mark.parametrize("prefix", ["minutes", "work", "data", "routine"])
def test_issued_ids_have_the_shape_and_are_unique_uuidv7(prefix):
    ids = [new_id(prefix) for _ in range(10_000)]
    assert len(set(ids)) == len(ids)
    for text in ids:
        assert _SHAPE.fullmatch(text)
        assert prefix_of(text) == prefix
        decoded = _decode(text)
        assert decoded.version == 7
        assert decoded.variant == uuid.RFC_4122


def test_order_follows_the_millisecond():
    now = 1_765_238_400_000
    for step in range(200):
        first = new_id("work", now_ms=now + step)
        second = new_id("work", now_ms=now + step + 1)
        assert first.removeprefix("work_") < second.removeprefix("work_")


def test_time_is_the_leading_48_bits():
    assert _decode(new_id("data", now_ms=1_765_238_400_123)).int >> 80 == 1_765_238_400_123


@pytest.mark.parametrize(
    "text",
    [
        "work_01jg3k8v5pex5vsknk084sn02",  # 25 字
        "work_01JG3K8V5PEX5VSKNK084SN02Q",  # 大文字
        "work_01jg3k8v5pex5vsknk084sn02i",
        "work_01jg3k8v5pex5vsknk084sn02l",
        "work_01jg3k8v5pex5vsknk084sn02o",
        "work_01jg3k8v5pex5vsknk084sn02u",
        "work_81jg3k8v5pex5vsknk084sn02q",  # 128 ビットを超える
        "work01jg3k8v5pex5vsknk084sn02q",
        "",
    ],
)
def test_malformed_ids_are_rejected(text):
    assert prefix_of(text) is None


def test_unknown_prefix_has_no_type():
    body = new_id("work").removeprefix("work_")
    assert prefix_of(f"memo_{body}") == "memo"  # 字の形は合う
    assert bundled_object_types().type_for_id(f"memo_{body}") is None
    assert bundled_object_types().type_for_id(f"work_{body}") == bundled_object_types().get("work")


def test_version_and_variant_are_checked():
    v7 = _decode(new_id("work")).int
    assert prefix_of(f"work_{_encode(v7)}") == "work"
    assert prefix_of(f"work_{_encode(uuid.uuid4().int)}") is None  # 版 4
    assert prefix_of(f"work_{_encode(v7 ^ (1 << 63))}") is None  # 変種が 0b10 でない


@pytest.mark.parametrize("prefix", ["", "Work", "work_", "a" * 21])
def test_bad_prefix_is_refused(prefix):
    with pytest.raises(ValueError):
        new_id(prefix)
