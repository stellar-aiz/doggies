"""札の ID の発行と形の検査（Issue #89 AC-1〜AC-3）。"""

import re
import uuid

import pytest

from doggies.domain.common.tags import generic_declaration
from doggies.utils.tag_id import new_id, parse_id

_SHAPE = re.compile(r"^(minutes|work|data|routine)_[0-9a-hjkmnp-tv-z]{26}$")


@pytest.mark.parametrize("prefix", ["minutes", "work", "data", "routine"])
def test_issued_ids_have_the_shape_and_are_unique_uuidv7(prefix):
    ids = [new_id(prefix) for _ in range(10_000)]
    assert len(set(ids)) == len(ids)
    for text in ids:
        assert _SHAPE.fullmatch(text)
        parsed = parse_id(text)
        assert parsed is not None
        assert parsed[0] == prefix
        assert parsed[1].version == 7
        assert parsed[1].variant == uuid.RFC_4122


def test_order_follows_the_millisecond():
    now = 1_765_238_400_000
    for step in range(200):
        first = new_id("work", now_ms=now + step)
        second = new_id("work", now_ms=now + step + 1)
        assert first.removeprefix("work_") < second.removeprefix("work_")


def test_time_is_the_leading_48_bits():
    parsed = parse_id(new_id("data", now_ms=1_765_238_400_123))
    assert parsed is not None
    assert parsed[1].int >> 80 == 1_765_238_400_123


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
    assert parse_id(text) is None


def test_unknown_prefix_has_no_type():
    body = new_id("work").removeprefix("work_")
    assert parse_id(f"memo_{body}") is not None  # 字の形は合う
    assert generic_declaration().type_for_id(f"memo_{body}") is None
    assert generic_declaration().type_for_id(f"work_{body}").name == "work"


def test_version_and_variant_are_checked():
    good = parse_id(new_id("work"))
    assert good is not None
    v4 = uuid.uuid4().int
    body = "".join("0123456789abcdefghjkmnpqrstvwxyz"[(v4 >> (5 * i)) & 31] for i in reversed(range(26)))
    assert parse_id(f"work_{body}") is None


@pytest.mark.parametrize("prefix", ["", "Work", "work_", "a" * 21])
def test_bad_prefix_is_refused(prefix):
    with pytest.raises(ValueError):
        new_id(prefix)
