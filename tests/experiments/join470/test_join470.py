"""試験対象を入れずに、保存音声の判定と結果の分類を確認する。"""

import struct
from urllib.request import Request, urlopen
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

    row = await run.measure(SimpleNamespace(run=fail), "teams", "main", b"", tmp_path)
    assert row["status"] == status
    assert row["reasons"]


async def test_adapter_cannot_hide_missing_tail(tmp_path):
    async def fake(provider, scenario, url, work):
        (work / "audio.f32").write_bytes(pcm([1, 2]))
        return run.expected("child")

    row = await run.measure(SimpleNamespace(run=fake), "teams", "child", b"", tmp_path)
    assert row["status"] == "失敗"
    assert "欠落" in row["reasons"]


async def test_wrong_frame_fails_even_with_identical_audio(tmp_path):
    async def wrong_frame(provider, scenario, url, work):
        async def accept(payload):
            (work / "audio.f32").write_bytes(payload)

        # 子を指示されても主のサーバーだけに記録し、同じ音声と成功の自己申告を返す。
        with urlopen(Request(url, data=b"1,2,3"), timeout=3) as response:
            assert response.status == 204
        await scenario.wrap(accept)(pcm([1, 2, 3]))
        return run.expected("child")

    row = await run.measure(SimpleNamespace(run=wrong_frame), "teams", "child", b"", tmp_path)
    assert row["actual"]["audio"] == row["expected"]["audio"]
    assert row["actual"]["trace"] == ["main/ 1,2,3"]
    assert row["status"] == "失敗"
    assert row["reasons"] == ["trace"]


async def test_retry_is_rejected_before_acceptance():
    scenario = run.Scenario("retry")
    received = []

    async def accept(data):
        received.append(data)

    deliver = scenario.wrap(accept)
    with pytest.raises(RuntimeError, match="模擬送信失敗"):
        await deliver(1)
    assert not scenario.received.is_set()
    await deliver(1)
    assert received == [1]
    assert scenario.rejected == 1


async def test_navigation_requires_ack():
    scenario = run.Scenario("navigate")
    history = []

    async def accept(data):
        history.append(data)

    async def feed(role, ids):
        history.append((role, ids))
        await scenario.wrap(accept)("受信")

    async def navigate(path):
        history.append(path)

    await scenario.play(feed, navigate)
    assert history == [("child", [1]), "受信", "/second", ("child", [2, 3]), "受信"]
