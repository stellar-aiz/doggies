"""試験対象を入れずに、保存音声の判定と結果の分類を確認する。"""

import struct
from types import SimpleNamespace

import pytest

from tests.experiments.join470 import run


def pcm(ids):
    return b"".join(struct.pack("<f", i / 8) * (137 if i == 3 else 4800) for i in ids)


@pytest.mark.parametrize(
    ("ids", "errors"),
    [
        ([1, 2, 3], []),
        ([1, 3], ["欠落"]),
        ([1, 2], ["欠落"]),
        ([1, 2, 2, 3], ["重複または余分な音声"]),
        ([2, 1, 3], ["順序違い"]),
        ([1, 1, 3], ["欠落", "重複または余分な音声"]),
    ],
)
def test_sequences(ids, errors):
    assert run.inspect_audio(pcm(ids), [1, 2, 3]) == (ids, errors)


def test_partial_tail():
    assert run.inspect_audio(pcm([1, 2, 3])[:-4], [1, 2, 3])[1] == ["破損または途中で切れた音声"]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (NotImplementedError("非対応"), "対象外"),
        (InterruptedError("環境不足"), "未実施"),
        (InterruptedError(), "失敗"),
        (TimeoutError(), "失敗"),
    ],
)
async def test_status(tmp_path, error, status):
    async def fail(*args):
        raise error

    row = await run.measure(SimpleNamespace(run=fail), "teams", "main", "", tmp_path)
    assert row["status"] == status
    assert row["reasons"]


async def test_adapter_cannot_hide_missing_tail(tmp_path):
    async def fake(provider, case, url, work):
        (work / "audio.f32").write_bytes(pcm([1, 2]))
        return run.expected(case)

    row = await run.measure(SimpleNamespace(run=fake), "teams", "child", "", tmp_path)
    assert row["status"] == "失敗"
    assert "欠落" in row["reasons"]
