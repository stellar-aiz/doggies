"""ブラウザの音声 hook（``_WEBRTC_JS``）と、それを受ける Python 側の口を検証する（#2496 / #2693）。

JS は node の偽の WebAudio / 偽の送信口で駆動する。「8 秒間応答しない」のような時間は
実時間を待たず**流した音声の量**で表す（0.1 秒 = 4800 サンプル）。
"""

import asyncio
import json
import shutil
import subprocess
from collections.abc import Awaitable, Callable

import pytest

from doggies.commands.shepherd import browser as b
from doggies.commands.shepherd.browser import _WEBRTC_JS
from doggies.services.runlog import RunLog

from .conftest import read_runlog_events

# 偽の WebAudio と送信口。``binding.mode`` で送信口の振る舞いを切り替える:
#   'ok'          … 1ms 後に受理
#   'hold'        … 受理せず保留。``release()`` で保留分をまとめて受理する
#   'rejectOnce'  … 次の 1 回だけ例外にして 'ok' に戻る
#   'rejectAlways'… 常に例外
# 受理した音声は ``received``（seq 順の Buffer）、報告は ``events`` に積む。
_HARNESS = r"""
const assert = require('node:assert/strict');
global.window = global;
const sources = [];
let processor;
const ctxs = [];
global.AudioContext = class {
    constructor() { this.destination = {}; ctxs.push(this); }
    createScriptProcessor() { processor = new Node(); return processor; }
    createGain() { const n = new Node(); n.gain = {}; return n; }
    createMediaStreamSource(stream) {
        if (stream.track.broken) throw new Error('track is broken');
        const n = new Node(); sources.push(n); return n;
    }
    async close() { this.closed = true; }
};
class Node {
    connect(target) { this.target = target; }
    disconnect() { this.disconnected = true; }
}
global.MediaStream = class { constructor([track]) { this.track = track; } };
const rtpStats = [];      // getStats() が返す inbound-rtp（累積値）
global.RTCPeerConnection = class {
    addEventListener(name, callback) { this.track = callback; }
    async getStats() { return new Map(rtpStats.map(s => [s.id, s])); }
};
// 観測の間隔タイマーと時計は偽物にする（fireIntervals() で 1 区間進める。clock はミリ秒）。
const intervals = [];
global.setInterval = (fn) => { intervals.push(fn); return intervals.length; };
global.clearInterval = () => {};
let clock = 0;
Object.defineProperty(global, 'performance', {value: {now: () => clock}, configurable: true, writable: true});
const fireIntervals = () => { for (const fn of intervals) fn(); };
// 偽の MediaStreamTrackProcessor（#2264）。installMstp() で有効にする。reader は push した frame を順に返し、
// 溜まっている frame は microtask で返す（本物の ReadableStream と同じ）。
const readers = [];
class FakeReader {
    constructor(track) {
        this.track = track; this.buf = []; this.waiters = []; this.closed = false; readers.push(this);
    }
    push(frame) {
        if (this.waiters.length) this.waiters.shift()({value: frame, done: false}); else this.buf.push(frame);
    }
    end() { this.closed = true; while (this.waiters.length) this.waiters.shift()({value: undefined, done: true}); }
    read() {
        if (this.track.readError) return Promise.reject(new Error('read failed'));
        if (this.buf.length) return Promise.resolve({value: this.buf.shift(), done: false});
        if (this.closed || this.cancelled) return Promise.resolve({value: undefined, done: true});
        return new Promise(resolve => this.waiters.push(resolve));
    }
    async cancel() { this.cancelled = true; this.buf = []; this.end(); }
}
const installMstp = () => {
    global.MediaStreamTrackProcessor = class {
        constructor({track, maxBufferSize}) {
            if (track.procError) throw new Error('processor failed');
            this.maxBufferSize = maxBufferSize;
            this.readable = {getReader: () => new FakeReader(track)};
        }
    };
};
const audioData = (planes, sampleRate = 48000) => ({
    numberOfFrames: planes[0].length, numberOfChannels: planes.length, sampleRate,
    copyTo(dst, {planeIndex}) { dst.set(planes[planeIndex]); }, close() { this.closed = true; },
});
const received = [];
const events = [];        // 失敗・捨ての報告（hook / at を除く）
const trackEvents = [];   // トラックの接続・切断の報告（#3104）
const hookEvents = [];    // 方式の切り替えと観測（#2264）
const reportMeta = [];    // 全報告の {hook, at}
const HOOK_EVENTS = ['audio_hook_switched', 'audio_capture_rate', 'audio_rtp_stats'];
const binding = {mode: 'ok', held: [], calls: 0};
binding.release = () => { const held = binding.held; binding.held = []; for (const h of held) h(); };
window.__shepherdAudioChunk = (value) => {
    binding.calls++;
    const accept = () => {
        for (const part of value.split('|')) received.push(Buffer.from(part, 'base64'));
    };
    if (binding.mode === 'rejectAlways') return Promise.reject(new Error('transport closed'));
    if (binding.mode === 'rejectOnce') { binding.mode = 'ok'; return Promise.reject(new Error('transport hiccup')); }
    if (binding.mode === 'hold') return new Promise(resolve => binding.held.push(() => { accept(); resolve(); }));
    return new Promise(resolve => setTimeout(() => { accept(); resolve(); }, 1));
};
window.__shepherdAudioEvent = async (payload) => {
    const {hook, at, ...rest} = JSON.parse(payload);
    reportMeta.push({hook, at});
    const target = rest.event.startsWith('audio_track_') ? trackEvents
        : HOOK_EVENTS.includes(rest.event) ? hookEvents : events;
    target.push(rest);
};
const track = (extra) => Object.assign(
    {kind: 'audio', addEventListener(name, callback) { this.end = callback; }}, extra);
const attach = (t) => { const pc = new RTCPeerConnection(); pc.track({track: t}); return pc; };
// 入力は 1 つの長い ramp。出力と突き合わせれば順序・欠け・重複がすべて分かる。
let produced = 0;
const rampSamples = (n) => {
    const samples = new Float32Array(n);
    for (let i = 0; i < n; i++) samples[i] = (produced + i) % 100000;
    produced += n;
    return samples;
};
const feedSeconds = (seconds) => {
    const samples = rampSamples(Math.round(seconds * 48000));
    processor.onaudioprocess({inputBuffer: {getChannelData: () => samples}});
};
// MSTP の reader へ ramp の続きを frame（既定 480 サンプル = 10 ms）で流す。
const feedFrames = (reader, seconds, frameSize = 480) => {
    let left = Math.round(seconds * 48000);
    while (left > 0) {
        const n = Math.min(frameSize, left);
        left -= n;
        reader.push(audioData([rampSamples(n)]));
    }
};
const expectedBytes = () => {
    const all = new Float32Array(produced);
    for (let i = 0; i < produced; i++) all[i] = i % 100000;
    return Buffer.from(all.buffer);
};
const tick = () => new Promise(resolve => setTimeout(resolve, 5));
const settle = async () => { for (let i = 0; i < 5; i++) await tick(); };
const out = (extra) => console.log(JSON.stringify(Object.assign({
    frames: Buffer.concat(received).length / 4, produced, calls: binding.calls, events, trackEvents, hookEvents,
    reportMeta,
}, extra)));
"""


def _run_js(checks: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("JavaScript検証にはnodeが必要")
    script = (
        _HARNESS
        + _WEBRTC_JS
        + "(async () => {\n"
        + checks
        + "\n})().catch(err => { console.error(err); process.exitCode = 1; });"
    )
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_all_tracks_share_clock_and_flush_tail():
    """複数 track は 1 つの mixer に繋がり、停止時に 100ms 未満の末尾も送られる（#2496）。 # [LOGIC]"""
    got = _run_js(r"""
    const first = track(), second = track();
    const pc = attach(first);
    pc.track({track: second});
    pc.track({track: second});
    assert.equal(sources.length, 2);
    assert.equal(sources[0].target, sources[1].target);
    assert.ok(!sources[0].disconnected);
    first.end();
    assert.ok(sources[0].disconnected);
    assert.ok(!sources[1].disconnected);
    feedSeconds(5001 / 48000);
    const result = await window.__shepherdAudioFlush();
    assert.equal(result.unsent_seconds, 0);
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    assert.ok(sources[1].disconnected);
    out({result});
    """)
    assert got["frames"] == 5001
    assert got["events"] == []
    # #3104: 接続・切断のたびに、そのフックでいま接続中の本数を報告する
    assert got["trackEvents"] == [
        {"event": "audio_track_attached", "tracks": 1, "track_id": None, "method": "script_processor"},
        {"event": "audio_track_attached", "tracks": 2, "track_id": None, "method": "script_processor"},
        {"event": "audio_track_ended", "tracks": 1, "track_id": None, "method": "script_processor"},
    ]
    # MSTP が無い環境では最初のトラックで ScriptProcessor に切り替え、その事実を残す（#2264）
    assert got["hookEvents"][0] == {
        "event": "audio_hook_switched",
        "from": None,
        "to": "script_processor",
        "reason": "unsupported",
        "error": None,
        "tracks": 1,
    }
    hooks = {m["hook"] for m in got["reportMeta"]}
    assert len(hooks) == 1 and all(m["at"] for m in got["reportMeta"])


def test_stall_then_resume_delivers_everything_in_order():
    """AC-1: 送信口が 8 秒分応答しなくても捨てない。再開後、保留中の音声も順番どおり届く。 # [LOGIC]"""
    got = _run_js(r"""
    attach(track());
    binding.mode = 'hold';
    for (let i = 0; i < 80; i++) feedSeconds(0.1);     // 8 秒分、応答なし
    await tick();
    assert.equal(received.length, 0);
    assert.equal(binding.held.length, 1);              // 送信中は 1 回だけ（順番を守る）
    binding.mode = 'ok';
    binding.release();
    for (let i = 0; i < 20; i++) feedSeconds(0.1);     // 再開後も続く
    for (let i = 0; i < 20; i++) await tick();
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    const result = await window.__shepherdAudioFlush();
    out({result});
    """)
    assert got["frames"] == 100 * 4800
    assert got["events"] == []
    assert got["result"]["last_error"] is None
    assert got["result"]["unsent_seconds"] == 0
    assert got["result"]["dropped_seconds"] == 0


def test_overflow_drops_oldest_and_reports_once():
    """AC-1b: 上限（300 秒分）を超えた分だけ古い順に捨て、再開後に量と区間を 1 回報告する。 # [LOGIC]"""
    got = _run_js(r"""
    attach(track());
    binding.mode = 'hold';
    for (let i = 0; i < 31; i++) feedSeconds(10);      // 310 秒分（送信中 10 秒 + 未送信 300 秒 → 10 秒超過）
    await tick();
    assert.equal(events.length, 0);                    // 報告は送信が戻ってから
    binding.mode = 'ok';
    binding.release();
    for (let i = 0; i < 400; i++) { await tick(); if (received.length >= 3000) break; }
    const result = await window.__shepherdAudioFlush();
    // 送信中だった最初の 10 秒 + 続く 300 秒のうち、古い 10 秒が捨てられている
    const expected = expectedBytes();
    const head = expected.subarray(0, 10 * 48000 * 4);
    const tail = expected.subarray(20 * 48000 * 4);
    assert.deepEqual(Buffer.concat(received), Buffer.concat([head, tail]));
    out({result});
    """)
    assert got["frames"] == 300 * 48000
    (event,) = got["events"]
    assert event["event"] == "audio_chunk_dropped"
    assert event["dropped"] == 100
    assert event["dropped_seconds"] == 10
    assert event["first_at"] <= event["last_at"]
    assert got["result"]["dropped_seconds"] == 10
    assert got["result"]["unsent_seconds"] == 0


def test_send_failure_is_retried_without_duplicates():
    """AC-2: 送信が 1 回例外になっても同じ分を次の刻みで再送して続く。重複も欠けも無く、理由が残る。 # [LOGIC]"""
    got = _run_js(r"""
    attach(track());
    binding.mode = 'rejectOnce';
    feedSeconds(0.1);
    await tick();
    assert.equal(received.length, 0);
    assert.equal(events.length, 1);
    feedSeconds(0.1);                                  // 次の刻みで再送
    for (let i = 0; i < 5; i++) await tick();
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    const result = await window.__shepherdAudioFlush();
    out({result});
    """)
    assert got["frames"] == 2 * 4800
    assert got["events"] == [
        {"event": "audio_hook_error", "where": "send", "error": "Error: transport hiccup"},
        {"event": "audio_hook_recovered", "attempts": 2, "seconds": 0.1},
    ]
    assert got["result"]["last_error"] is None  # 回復したので消える


def test_broken_track_is_isolated():
    """AC-2b: トラック 1 本の接続失敗はその 1 本だけ。登録されず、他の音声は届き、理由が残る。 # [LOGIC]"""
    got = _run_js(r"""
    const good = track(), bad = track({broken: true});
    const pc = attach(good);
    pc.track({track: bad});
    assert.equal(sources.length, 1);
    feedSeconds(0.2);
    for (let i = 0; i < 5; i++) await tick();
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    const result = await window.__shepherdAudioFlush();
    out({result});
    """)
    assert got["frames"] == 2 * 4800
    assert got["events"] == [{"event": "audio_hook_error", "where": "track", "error": "Error: track is broken"}]
    assert got["trackEvents"] == [
        {"event": "audio_track_attached", "tracks": 1, "track_id": None, "method": "script_processor"}
    ]
    assert got["result"]["unsent_seconds"] == 0


def test_flush_sends_pending_after_ticks_stop():
    """AC-6 ①: 音声の刻みが止まった後に未送信が残っていても、flush がまとめて送り切る。 # [LOGIC]"""
    got = _run_js(r"""
    attach(track());
    binding.mode = 'hold';
    for (let i = 0; i < 25; i++) feedSeconds(1);       // 25 秒分、応答なし
    const flushing = window.__shepherdAudioFlush();    // 刻みはもう来ない
    binding.mode = 'ok';
    binding.release();
    const result = await flushing;
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    out({result});
    """)
    assert got["frames"] == 25 * 48000
    assert got["calls"] == 4  # 送信中だった最初の 1 秒 + 10 秒 + 10 秒 + 4 秒
    assert got["result"]["unsent_seconds"] == 0


def test_flush_gives_up_when_sending_keeps_failing():
    """AC-6 ②: 失敗が続いても刻みごとに再送し（同じ文面の報告は 1 回）、flush は 2 回続けて失敗したら
    諦めて理由の文面と未送信の秒数を返す。 # [LOGIC]"""
    got = _run_js(r"""
    attach(track());
    binding.mode = 'rejectAlways';
    for (let i = 0; i < 15; i++) { feedSeconds(0.1); await tick(); }
    const callsBeforeFlush = binding.calls;
    const result = await window.__shepherdAudioFlush();
    out({result, callsBeforeFlush});
    """)
    assert got["frames"] == 0
    assert got["callsBeforeFlush"] == 15  # 刻みごとに再送している
    assert got["calls"] == 17  # flush は 2 回失敗して諦める
    assert got["events"] == [{"event": "audio_hook_error", "where": "send", "error": "Error: transport closed"}]
    assert got["result"]["last_error"] == "Error: transport closed"
    assert got["result"]["unsent_seconds"] == 1.5
    assert got["result"]["dropped_seconds"] == 0


def test_mstp_single_track_delivers_every_sample():
    """#2264 AC-1: トラック 1 本は MSTP で読み、480 以外の長さの frame も 2 ch の frame も欠けず順に届く。
    flush 直前に溜まっていた frame と 100 ms 未満の末尾も送られる。 # [LOGIC]"""
    got = _run_js(r"""
    installMstp();
    attach(track());
    assert.equal(readers.length, 1);
    feedFrames(readers[0], 0.5);
    feedFrames(readers[0], 0.1, 441);
    // 2 ch: 平均が ramp になる 2 枚の plane
    const n = 480, left = new Float32Array(n), right = new Float32Array(n);
    for (let i = 0; i < n; i++) { const v = (produced + i) % 100000; left[i] = v - 1; right[i] = v + 1; }
    produced += n;
    readers[0].push(audioData([left, right]));
    await settle();
    feedFrames(readers[0], 41 / 48000, 41);            // flush の直前に溜まった末尾
    const result = await window.__shepherdAudioFlush();
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    assert.ok(readers[0].cancelled);
    out({result});
    """)
    assert got["frames"] == 0.6 * 48000 + 480 + 41
    assert got["events"] == []
    assert got["trackEvents"] == [{"event": "audio_track_attached", "tracks": 1, "track_id": None, "method": "mstp"}]
    assert [e["event"] for e in got["hookEvents"]] == ["audio_capture_rate"]  # 切り替えは無い
    assert got["result"]["unsent_seconds"] == 0


def test_mstp_track_replacement_keeps_order():
    """#2264 AC-2: 1 本目が ended した後に 2 本目が来たら、MSTP のまま新しい reader で読み、順に届く。 # [LOGIC]"""
    got = _run_js(r"""
    installMstp();
    const first = track({id: 'a'}), second = track({id: 'b'});
    const pc = attach(first);
    feedFrames(readers[0], 0.3);
    first.end();                                       // ended の時点で溜まっていた分も読み切る
    readers[0].end();
    pc.track({track: second});
    feedFrames(readers[1], 0.2);
    await settle();
    const result = await window.__shepherdAudioFlush();
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    out({result});
    """)
    assert got["frames"] == 0.5 * 48000
    assert got["trackEvents"] == [
        {"event": "audio_track_attached", "tracks": 1, "track_id": "a", "method": "mstp"},
        {"event": "audio_track_ended", "tracks": 0, "track_id": "a", "method": "mstp"},
        {"event": "audio_track_attached", "tracks": 1, "track_id": "b", "method": "mstp"},
    ]
    assert all(e["event"] != "audio_hook_switched" for e in got["hookEvents"])


def test_second_live_track_switches_whole_hook_once():
    """#2264 AC-3: 1 本目が生きているうちに 2 本目が来たら、フック全体を ScriptProcessor に切り替える。
    MSTP は止まり（以後の frame は取らない）、両トラックが 1 つの mixer に繋がり、1 本に戻っても戻さない。 # [LOGIC]"""
    got = _run_js(r"""
    installMstp();
    const first = track({id: 'a'}), second = track({id: 'b'}), third = track({id: 'c'});
    const pc = attach(first);
    feedFrames(readers[0], 0.2);
    await settle();
    pc.track({track: second});
    assert.ok(readers[0].cancelled);
    readers[0].push(audioData([new Float32Array(480).fill(-7)]));   // 止めた後の frame は取らない
    assert.equal(sources.length, 2);
    assert.equal(sources[0].target, sources[1].target);
    feedSeconds(0.3);
    second.end();
    pc.track({track: third});                          // 1 本に戻っても MSTP に戻さない
    assert.equal(readers.length, 1);
    assert.equal(sources.length, 3);
    await settle();
    const result = await window.__shepherdAudioFlush();
    assert.deepEqual(Buffer.concat(received), expectedBytes());   // 二重にも欠けにもならない
    out({result});
    """)
    assert got["frames"] == 0.5 * 48000
    switched = [e for e in got["hookEvents"] if e["event"] == "audio_hook_switched"]
    assert switched == [
        {
            "event": "audio_hook_switched",
            "from": "mstp",
            "to": "script_processor",
            "reason": "two_live_tracks",
            "error": None,
            "tracks": 2,
        }
    ]
    assert [e["method"] for e in got["trackEvents"]] == [
        "mstp",
        "script_processor",
        "script_processor",
        "script_processor",
    ]


@pytest.mark.parametrize(
    ("setup", "reason", "error"),
    [
        ("const t = track({procError: true}); attach(t);", "reader_error", "Error: processor failed"),
        ("const t = track({readError: true}); attach(t);", "reader_error", "Error: read failed"),
        (
            "const t = track(); attach(t); readers[0].push(audioData([new Float32Array(441)], 44100));",
            "sample_rate",
            "44100",
        ),
    ],
)
def test_mstp_failure_falls_back_to_script_processor(setup, reason, error):
    """#2264 AC-4: MSTP を作れない / 読めない / 48 kHz でない → ScriptProcessor に切り替えて音声は続く。 # [LOGIC]"""
    got = _run_js(
        r"""
    installMstp();
    """
        + setup
        + r"""
    await settle();
    assert.equal(sources.length, 1);
    feedSeconds(0.2);
    await settle();
    const result = await window.__shepherdAudioFlush();
    assert.deepEqual(Buffer.concat(received), expectedBytes());
    out({result});
    """
    )
    (switched,) = [e for e in got["hookEvents"] if e["event"] == "audio_hook_switched"]
    assert switched["reason"] == reason
    assert switched["error"] == error
    assert switched["to"] == "script_processor"
    assert got["frames"] == 0.2 * 48000


def test_capture_rate_and_rtp_stats_every_interval():
    """#2264 AC-5: 取り出し量と実経過時間、受信統計の区間差分を間隔ごとと終了時に出す。
    音声が止まった区間も 0 で出る。 # [LOGIC]"""
    got = _run_js(r"""
    installMstp();
    rtpStats.push({id: 'r1', type: 'inbound-rtp', kind: 'audio', trackIdentifier: 'a',
                   totalSamplesReceived: 1000, concealedSamples: 10, packetsLost: 1, jitterBufferDelay: 0.5});
    attach(track({id: 'a'}));
    feedFrames(readers[0], 1);
    await settle();
    clock = 60000;
    rtpStats[0] = Object.assign({}, rtpStats[0], {totalSamplesReceived: 2881000, concealedSamples: 30});
    fireIntervals();
    await settle();
    clock = 120000;                                    // 音声が来ない区間
    fireIntervals();
    await settle();
    clock = 130000;
    const result = await window.__shepherdAudioFlush();
    out({result});
    """)
    rates = [e for e in got["hookEvents"] if e["event"] == "audio_capture_rate"]
    assert rates == [
        {"event": "audio_capture_rate", "produced_seconds": 1, "wall_seconds": 60, "method": "mstp", "tracks": 1},
        {"event": "audio_capture_rate", "produced_seconds": 0, "wall_seconds": 60, "method": "mstp", "tracks": 1},
        {"event": "audio_capture_rate", "produced_seconds": 0, "wall_seconds": 10, "method": "mstp", "tracks": 1},
    ]
    stats = [e for e in got["hookEvents"] if e["event"] == "audio_rtp_stats"]
    assert stats[0] == {
        "event": "audio_rtp_stats",
        "track_id": "a",
        "total_samples_received": 2881000,
        "concealed_samples": 30,
        "packets_lost": 1,
        "jitter_buffer_delay": 0.5,
        "wall_seconds": 60,
    }
    assert stats[1]["total_samples_received"] == 0 and stats[1]["wall_seconds"] == 60
    assert len(stats) == 3


# ---------------------------------------------------------------------------
# Python 側の口（_WebRTCAudioSink / _flush_webrtc_audio）
# ---------------------------------------------------------------------------


def _events(runlog: RunLog, name: str) -> list[dict]:
    if not (runlog.dir / "events.jsonl").exists():
        return []
    return [e for e in read_runlog_events(runlog.dir) if e["event"] == name]


def test_sink_queues_whole_batch_and_marks_start_once(tmp_path):
    """批量は全チャンクを復号してからキューへ入れる。開始の目印は最初の批量で 1 回だけ。 # [LOGIC]"""
    import base64

    queue: asyncio.Queue[bytes] = asyncio.Queue()
    started: list[float] = []
    sink = b._WebRTCAudioSink(queue, on_started=started.append)
    chunk = base64.b64encode(b"\x00" * (4800 * 4)).decode()

    async def run() -> None:
        await sink.on_chunk("|".join([chunk, chunk, chunk]))
        await sink.on_chunk(chunk)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        asyncio.run(run())
        assert len(_events(runlog, "audio_capture_started")) == 1
    assert queue.qsize() == 4
    assert len(started) == 1


def test_capture_ends_at_the_last_audio_arrival(monkeypatch):
    """#3237: 録音の終了時刻は最後に音声が届いた時刻（退出時の flush で届いた末尾を含む）。 # [LOGIC]

    ブラウザと会議への参加は偽物に差し替え、JS から届く音声だけを流す（実際の会議には入らない）。
    """
    import base64
    import contextlib

    now = [100.0]
    monkeypatch.setattr(b.time, "time", lambda: now[0])
    chunk = base64.b64encode(b"\x00" * (4800 * 4)).decode()
    exposed: dict[str, Callable[[str], Awaitable[None]]] = {}

    class _Context:
        async def expose_function(self, name, fn):
            exposed[name] = fn

        async def add_init_script(self, _script):
            return None

    @contextlib.asynccontextmanager
    async def fake_browser_context(**_kwargs):
        yield _Context(), object()

    @contextlib.asynccontextmanager
    async def fake_joined_session(_joiner, _page, on_joined=None):
        await exposed["__shepherdAudioChunk"](chunk)
        now[0] = 1_000.0
        await exposed["__shepherdAudioChunk"](chunk)
        yield

    async def fake_flush(_page):
        now[0] = 2_800.0
        await exposed["__shepherdAudioChunk"](chunk)  # 退出時に送り切った末尾
        now[0] = 9_999.0  # 届いた後の時刻は終了時刻にしない
        return True

    monkeypatch.setattr(b, "resolve_meeting_joiner", lambda _url, **_kw: object())
    monkeypatch.setattr(b, "_browser_context", fake_browser_context)
    monkeypatch.setattr(b, "_joined_session", fake_joined_session)
    monkeypatch.setattr(b, "_flush_webrtc_audio", fake_flush)
    capture = b.WebRTCBrowserCapture("https://teams.microsoft.com/l/meetup-join/x")
    stop = asyncio.Event()
    stop.set()
    queue: asyncio.Queue[bytes] = asyncio.Queue()
    asyncio.run(capture.stream(queue, stop))
    assert queue.qsize() == 3
    assert capture.started_at == pytest.approx(99.9) and capture.ended_at == 2_800.0
    assert capture.incomplete is False


def test_sink_without_audio_has_no_arrival_time():
    """#3237: 音声が 1 度も届かなければ終了時刻は無い（空の批量は数えない）。 # [LOGIC]"""
    sink = b._WebRTCAudioSink(asyncio.Queue(), on_started=lambda _t: None)
    asyncio.run(sink.on_chunk(""))
    assert sink.last_received_at is None


def test_sink_records_only_allowed_hook_events(tmp_path):
    """JS の報告は許可した語彙とキーだけ、型を揃えて RunLog に書く。全報告に共通の hook / at も通す。 # [LOGIC]"""
    sink = b._WebRTCAudioSink(asyncio.Queue(), on_started=lambda _t: None)

    async def run() -> None:
        await sink.on_event(
            json.dumps(
                {
                    "event": "audio_hook_error",
                    "where": "send",
                    "error": "boom",
                    "stage": "evil",
                    "hook": "h1",
                    "at": "2026-12-22T00:00:00.000Z",
                }
            )
        )
        await sink.on_event(json.dumps({"event": "audio_hook_error", "where": "elsewhere", "error": 42}))
        await sink.on_event(
            json.dumps(
                {
                    "event": "audio_chunk_dropped",
                    "dropped": 30,
                    "dropped_seconds": "3.0",
                    "first_at": "a",
                    "last_at": "b",
                }
            )
        )
        await sink.on_event(
            json.dumps({"event": "audio_track_attached", "tracks": "2", "track_id": "abc", "hook": "h1", "at": "t2"})
        )
        await sink.on_event(
            json.dumps({"event": "audio_hook_switched", "from": "mstp", "to": "script_processor", "reason": "evil"})
        )
        await sink.on_event(
            json.dumps(
                {"event": "audio_capture_rate", "produced_seconds": 59.5, "wall_seconds": "60", "method": "mstp"}
            )
        )
        await sink.on_event(json.dumps({"event": "listen_start", "x": 1}))
        await sink.on_event("not json")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        asyncio.run(run())
        first, second = _events(runlog, "audio_hook_error")
        assert first["payload"] == {
            "source": "webrtc",
            "hook": b._diagnostic_id("h1"),
            "at": "2026-12-22T00:00:00.000Z",
            "where": "send",
            "error": "other",
        }
        assert first["level"] == "warning"
        assert second["payload"] == {"source": "webrtc", "hook": None, "at": None, "where": "unknown", "error": "other"}
        (dropped,) = _events(runlog, "audio_chunk_dropped")
        assert dropped["payload"] == {
            "source": "webrtc",
            "hook": None,
            "at": None,
            "dropped": 30,
            "dropped_seconds": 3.0,
            "first_at": None,
            "last_at": None,
        }
        (attached,) = _events(runlog, "audio_track_attached")
        assert attached["level"] == "info"  # 正常時の状態。警告ではない（#3104）
        assert attached["payload"] == {
            "source": "webrtc",
            "hook": b._diagnostic_id("h1"),
            "at": None,
            "tracks": 2,
            "track_id": b._diagnostic_id("abc"),
            "method": None,
        }
        assert _events(runlog, "listen_start") == []
        # #2264: 方式の切り替えと取り出し量も許可語彙を通って残る（未知の理由は unknown に丸める）
        (switched,) = _events(runlog, "audio_hook_switched")
        assert switched["level"] == "warning"
        assert switched["payload"]["from"] == "mstp"
        assert switched["payload"]["reason"] == "unknown"
        (rate,) = _events(runlog, "audio_capture_rate")
        assert rate["level"] == "info"
        assert rate["payload"]["wall_seconds"] == 60.0
        assert rate["payload"]["produced_seconds"] == 59.5


class _Frame:
    """flush の戻り値（dict）か、flush の代わりに await する coroutine 関数を持つ偽の frame。"""

    def __init__(self, flush: dict | None | Callable[[], Awaitable[None]], status: dict | None = None):
        self._flush = flush
        self._status = status

    async def evaluate(self, script: str):
        if "__shepherdAudioStatus" in script:
            return self._status
        if callable(self._flush):
            return await self._flush()
        return self._flush


class _Page:
    def __init__(self, *frames):
        self.frames = list(frames)


def test_flush_reports_error_text_and_seconds(tmp_path):
    """AC-6 ②: 送り切れなかった frame は理由の文面と未送信・捨てた秒数付きで不完全になる。 # [LOGIC]"""
    page = _Page(
        _Frame({"last_error": None, "unsent_seconds": 0, "dropped_seconds": 0}),
        _Frame({"last_error": "Error: transport closed", "unsent_seconds": 1.5, "dropped_seconds": 0}),
    )
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        assert asyncio.run(b._flush_webrtc_audio(page)) is False
        (event,) = _events(runlog, "audio_recording_incomplete")
    assert event["payload"] == {
        "source": "webrtc",
        "reason": "flush_failed",
        "error": "Error",
        "unsent_seconds": 1.5,
        "dropped_seconds": 0,
    }


def test_flush_marks_dropped_audio_incomplete(tmp_path):
    """送り切れても会議中に捨てた分があれば不完全。 # [LOGIC]"""
    page = _Page(_Frame({"last_error": None, "unsent_seconds": 0, "dropped_seconds": 10}))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        assert asyncio.run(b._flush_webrtc_audio(page)) is False
        (event,) = _events(runlog, "audio_recording_incomplete")
    assert event["payload"]["reason"] == "chunks_dropped"
    assert event["payload"]["dropped_seconds"] == 10


def test_flush_timeout_collects_status_without_the_binding(tmp_path, monkeypatch):
    """AC-6 ③: flush が返らなければ打ち切り、送信口に依存しない status の値を同じ payload に載せる。 # [LOGIC]"""
    monkeypatch.setattr(b, "_WEBRTC_FLUSH_TIMEOUT_S", 0.05)

    async def never():
        await asyncio.sleep(10)

    page = _Page(
        _Frame(never, status={"last_error": "Error: stuck", "unsent_seconds": 42.5, "dropped_seconds": 0, "extra": 1})
    )
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        assert asyncio.run(b._flush_webrtc_audio(page)) is False
        (event,) = _events(runlog, "audio_recording_incomplete")
    assert event["payload"] == {
        "source": "webrtc",
        "reason": "flush_failed",
        "error": "TimeoutError",
        "error_type": "TimeoutError",
        "unsent_seconds": 42.5,
        "dropped_seconds": 0,
    }


def test_flush_complete_when_nothing_was_lost(tmp_path):
    page = _Page(_Frame(None), _Frame({"last_error": None, "unsent_seconds": 0, "dropped_seconds": 0}))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        assert asyncio.run(b._flush_webrtc_audio(page)) is True
        assert _events(runlog, "audio_recording_incomplete") == []


async def test_diagnostic_excludes_meeting_credentials_and_audio(tmp_path):
    from doggies.commands.shepherd.join_lifecycle import emit_direct_url_outcome, fail_pre_click_exception
    from unittest.mock import AsyncMock

    sink = b._WebRTCAudioSink(asyncio.Queue(), on_started=lambda _: None)
    url = "https://teams.microsoft.com/meet/PRIVATE-ID?token=PRIVATE-TOKEN"
    page = AsyncMock()
    page.url = url
    page.content.return_value = "<p>会議</p>"
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        emit_direct_url_outcome("teams", reason="prejoin_visible", url=url, elapsed_ms=10)
        exc = await fail_pre_click_exception(page, provider="teams", exc=RuntimeError(url))
        await sink.on_event(
            json.dumps(
                {
                    "event": "audio_hook_error",
                    "where": "send",
                    "error": "Error: " + url,
                    "pcm": "PRIVATE-AUDIO",
                    "hook": url,
                }
            )
        )
        await sink.on_event(
            json.dumps({"event": "audio_hook_recovered", "attempts": 1, "seconds": 2, "token": "PRIVATE-TOKEN"})
        )
        text = runlog.events_path.read_text()
    assert "teams_meet" in text and "audio_hook_recovered" in text
    assert "PRIVATE" not in text + exc.detail and "https://" not in text
