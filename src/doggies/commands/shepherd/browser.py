# pylint: disable=too-many-lines
"""ブラウザBot: Playwright で会議参加 + 音声キャプチャ。

## Strategy の分離

3つの独立した Strategy が揃うことで全組み合わせが成立する:

    MeetingJoiner     ×  AudioCapture        ×  STTEngine
    (--join)             (音源)                 (--stt)
    TeamsSession         PulseAudioCapture      FasterWhisperEngine
    ZoomSession          WebRTCBrowserCapture   NativeEngine (via systap)
    GoogleMeetSession                          WhisperEngine (via systap)

MeetingJoiner は「参加して止まるまで待つ」だけで音声を知らない。
AudioCapture は「音声バイト列を流す」だけで会議参加を知らない。

## 例外: WebRTCBrowserCapture

WebRTC JS hook は page.goto より前に init_script を注入しなければならず、
MeetingJoiner と AudioCapture でブラウザ context を共有する必要がある。
この結合は技術的必然であり、PulseAudioCapture + MeetingJoiner の分離モデルと
対比して build_audio_source() が環境を判断して使い分ける。

## 音声フォーマット

AudioCapture 実装が流すバイト列: Float32 LE, 48kHz, mono
（FasterWhisperEngine が直接消費できる形式）。
"""

from __future__ import annotations

import asyncio
import time
import base64
import contextlib
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from doggies.domain.shepherd.ports import AudioSourceUnavailable
from doggies.commands.shepherd.meeting_session import SESSION_PATH_ENV
from doggies.services.connector_meeting_session import SETUP_HINT
from doggies.commands.shepherd.chat_diagnostics import (
    dump_teams_send_diagnostics,
    dump_zoom_chat_diagnostics,
    emit_teams_send_degraded,
)
from doggies.commands.shepherd.join_lifecycle import (
    _GOOGLE_MEET_JOINED_MARKERS,
    _GOOGLE_MEET_LOBBY_MARKERS,
    _GOOGLE_MEET_PREJOIN_MARKERS,
    _GOOGLE_MEET_PREJOIN_TERMINAL_MARKERS,
    _GOOGLE_MEET_TERMINAL_MARKERS,
    _PREJOIN_RACE_CEILING_MS,
    _race_markers,
    _TEAMS_JOINED_MARKERS,
    _TEAMS_LOBBY_MARKERS,
    _TEAMS_PREJOIN_MARKERS,
    _TEAMS_TERMINAL_MARKERS,
    _ZOOM_JOINED_MARKERS,
    _ZOOM_PREJOIN_MARKERS,
    _ZOOM_PREJOIN_TERMINAL_MARKERS,
    confirm_join,
    emit_direct_url_outcome,
    emit_join_phase,
    emit_prejoin_race,
    fail_join_button_disabled,
    fail_prejoin,
    page_url,
    redact_meeting_url,
    run_pre_click,
)
from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)

# Shepherd のアバター画像（Chromium の fake camera に流す）。原本は透過 PNG（#2282）
_ASSETS_DIR = Path(__file__).parent.parent.parent.parent.parent / "assets" / "brand"
_DEFAULT_AVATAR = _ASSETS_DIR / "shepherd.png"

_CONSENT_MESSAGE = "Shepherd (ステラアイズ) が入室しました。会議の文字起こしを行います。記録は社内のみで利用されます。"

# Bot の表示名。Teams は 2026-09 から表示名に「英文字・数字・スペース・- ' . _ @ のみ」の検証規則を
# 課し、違反すると prejoin の参加ボタンが disabled のまま enable されない（#1965 で旧既定
# ``Shepherd (ステラアイズ)`` が括弧と日本語で拒否され 4 run 全滅）。既定値は全プロバイダで
# この規則を満たす ASCII に揃える。
_DEFAULT_DISPLAY_NAME = "Shepherd - Stellar AIz"
_TEAMS_DISPLAY_NAME_DISALLOWED = re.compile(r"[^A-Za-z0-9 \-'._@]")
# 参加ボタンが enable になるまでの上限。表示名検証エラー等で永久に enable されないケースを
# Playwright 既定の 30s click timeout（bare TimeoutError）に飲ませず、理由付きで打ち切る (#1965)。
_TEAMS_JOIN_BUTTON_ENABLED_TIMEOUT_MS = 15_000
# light-meetings 直行 URL で prejoin が出るまでの上限 (#2230)。probe の実測は 3.0 秒（redirect
# ゼロ）なので 10 秒あれば十分で、超えたら Teams 側の事情とみなして launcher 経路へ落とす。
# 直行が空振りしても launcher 経路の 30 秒を削らないため、prejoin の壁時計は最悪
# 10 + 30 = 40 秒になる（``JOINER_JOIN_BUDGET_S`` がこれを織り込む）。
_TEAMS_DIRECT_PREJOIN_TIMEOUT_MS = 10_000
# 参加ボタンが disabled のとき画面が出している理由を読む。Teams は表示名の検証文言を
# ``role="alert"``（``field-*__validationMessage``）に、カメラ/マイク状態をボタンの
# ``aria-describedby`` 先に出す（2026-09-06 実機 DOM）。
_TEAMS_JOIN_DISABLED_DETAIL_JS = """() => {
    const btn = document.querySelector('[data-tid="prejoin-join-button"]');
    const ids = ((btn && btn.getAttribute('aria-describedby')) || '').split(/\\s+/).filter(Boolean);
    const describedby = ids
        .map(i => { const el = document.getElementById(i); return el ? el.innerText.trim() : ''; })
        .filter(Boolean);
    const alerts = [...document.querySelectorAll('[role="alert"]')].map(el => el.innerText.trim()).filter(Boolean);
    const name = document.querySelector('[data-tid="prejoin-display-name-input"]');
    return {
        disabled: btn ? btn.disabled : null,
        alerts,
        describedby,
        display_name_value: name ? name.value : null,
    };
}"""


def teams_display_name(name: str) -> str:
    """Teams の表示名検証規則に合わせて ``name`` を正規化する (#1965)。

    ``TeamsSession.name_part`` で許可外の文字を落とし、全部落ちて空になったら ``_DEFAULT_DISPLAY_NAME`` に戻す。
    純関数で、ログは呼び元（``_join_page``）が出す。
    """
    return TeamsSession.name_part(name) or _DEFAULT_DISPLAY_NAME


_STEALTH_SCRIPT = """
(() => {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    Object.defineProperty(navigator, 'languages', {
        get: () => ['ja-JP', 'ja', 'en-US', 'en']
    });
    window.chrome = window.chrome || { runtime: {} };

    // msteams:// 等の外部プロトコル起動を抑制。
    // launcher.html は <iframe src="msteams:..."> を HTML 直書きするため
    // パース時点で起動が走る。以下の 4 箇所すべてを塞がないと抜け道になる。
    const blocked = ['msteams:', 'ms-teams:', 'zoommtg:', 'zoomus:'];

    // 1. iframe.src setter
    const srcDesc = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'src');
    if (srcDesc && srcDesc.set) {
        Object.defineProperty(HTMLIFrameElement.prototype, 'src', {
            configurable: true,
            get() { return srcDesc.get.call(this); },
            set(v) {
                if (typeof v === 'string' && blocked.some(s => v.startsWith(s)))
                    return srcDesc.set.call(this, 'about:blank');
                return srcDesc.set.call(this, v);
            },
        });
    }

    // 2. Element.prototype.setAttribute (src 属性経由)
    const origSetAttr = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function(name, value) {
        if (name === 'src' && typeof value === 'string' && blocked.some(s => value.startsWith(s)))
            return origSetAttr.call(this, name, 'about:blank');
        return origSetAttr.call(this, name, value);
    };

    // 3. HTML パース時点で既に src が入っている iframe を MutationObserver で書き換え
    const fixExistingIframes = () => {
        document.querySelectorAll('iframe').forEach(f => {
            const s = f.getAttribute('src') || '';
            if (blocked.some(p => s.startsWith(p))) f.setAttribute('src', 'about:blank');
        });
    };
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', fixExistingIframes);
    } else {
        fixExistingIframes();
    }
    new MutationObserver(fixExistingIframes).observe(
        document.documentElement || document,
        { childList: true, subtree: true, attributes: true, attributeFilter: ['src'] }
    );

    // 4. window.location.href への代入経由の msteams:// も塞ぐ
    const locProto = Object.getPrototypeOf(window.location);
    const hrefDesc = Object.getOwnPropertyDescriptor(locProto, 'href');
    if (hrefDesc && hrefDesc.set) {
        Object.defineProperty(window.location, 'href', {
            configurable: true,
            get() { return hrefDesc.get.call(this); },
            set(v) {
                if (typeof v === 'string' && blocked.some(s => v.startsWith(s))) return;
                return hrefDesc.set.call(this, v);
            },
        });
    }
})();
"""

# 取り出し方（#2264）。WebAudio の取り出し（ScriptProcessorNode）は描画の時計でしか進まず、bot が
# 後回しにされて時計が遅れた分の音は捨てられて戻らない（実測: background 優先度で 3.3% 欠ける）。
# そこでトラックが 1 本のあいだは MediaStreamTrackProcessor（MSTP）で、時計の上流にある待ち行列
# （maxBufferSize）から読む（同条件で 0.4%）。join の Teams 音声は 1 本の想定で、2 本以上を混ぜるのは
# WebAudio にしかできないため、2 本目が同時に生きたら**フック全体**を ScriptProcessor に切り替えて
# 戻さない（混在させない＝二重取りしない）。MSTP が無い・48 kHz でない・読み取り例外でも同じく切り替える。
# AudioWorklet は描画の時計の中にあるので効かない（加えてモジュール読み込みが環境によって失敗する）。
# CDP expose_function 経由で Python に渡すため PNA/CSP の制約を回避できる。
#
# 転送の規律（#2693。判断の基準は録音の完全性）:
# - 未送信は捨てずにブラウザ内へ溜める（上限 MAX_PENDING_S 秒分、Float32 本体で約 58 MB。
#   送信中の分も数える）。上限を超えたときだけ古い分から捨て、量と区間を報告する。
#   この上限は記憶量の制約で、Python 側 ``_idle_monitor`` の 300 秒（到着の間隔）とは独立。
# - 送信は 1 回 MAX_BATCH_S 秒分まで詰め、完了して未送信が残っていれば直ちに次を送る
#   （実測: 10 秒分 1 回 = 0.03 秒、300 秒分 1 回 = 11.5 秒。後者は flush の打ち切りを超える）。
# - 未送信は「批量の列」1 本で持つ。末尾の批量が MAX_BATCH_S 秒分に達するまで新しい音声を
#   継ぎ足し、送信は先頭の批量から行う。失敗した批量は捨てず、符号化済みのまま先頭へ戻して
#   次の音声の刻み（onaudioprocess）で再送する。タイマーは持たない。Python 側は批量を全部
#   復号してからキューへ入れるので、失敗した送信は何も入っていない（再送しても重複しない）。
# - 一度の失敗で以後を捨てる状態（旧 ``failure``）は持たない。失敗と捨てた量は
#   __shepherdAudioEvent で会議中に報告する（同じ失敗の繰り返しは報告せず、回復時に回数を添える）。
# - 音声トラック 1 本の接続失敗はその 1 本だけ諦める。AudioContext の初期化失敗は次の
#   トラックで再び試みる。
_WEBRTC_JS = """
(() => {
    if (window.__shepherdAudioHook) return;
    window.__shepherdAudioHook = true;
    const RATE = 48000;
    const CHUNK = 4800;                 // 0.1 秒
    const MAX_PENDING_S = 300;
    const MAX_BATCH_S = 10;
    const MAX_PENDING = RATE * MAX_PENDING_S;
    const MAX_BATCH = RATE * MAX_BATCH_S;
    // MSTP の待ち行列の上限（frame 数。10 ms/frame で 30 秒分）。既定 1 では main thread が止まった分を
    // 捨てる（実測: 800 ms 塞ぐと約 700 ms 欠ける。100 以上なら欠けない）。
    // stellar:debt(test) 実測は 0.8 秒の停止まで。upgrade: 長い停止での保持を実機で測る
    const MSTP_BUFFER = 3000;
    const RATE_INTERVAL_MS = 60000;     // 取り出し量・受信統計の観測間隔
    const live = new Set();             // いま生きている（ended していない）音声トラック
    const sources = new Map();          // ScriptProcessor に繋いだトラック → 入力ノード
    const pcs = [];                     // 受信統計を取る RTCPeerConnection
    let method = null;                  // 'mstp' | 'script_processor'（未定は null）
    let mstp = null;                    // 読んでいる MSTP {track, reader, done, loop}
    let retiring = Promise.resolve();   // 終わった MSTP の読み切り（次の reader はこれを待つ）
    let ctx, processor, sink;
    let accum = new Float32Array(CHUNK);   // 0.1 秒に満たない取り出し済みの音声（先頭 filled サンプル）
    let filled = 0;
    let queue = [];             // 未送信の批量 {chunks, samples, encoded, failures}（古い順）
    let pendingSamples = 0;     // queue + 送信中
    let inflight = null;        // 送信中の Promise（true = 成功 / false = 失敗 で解決）
    let stopped = false;
    let lastError = null;
    const dropped = {samples: 0, first: null, last: null, reported: 0};
    const rate = {timer: null, since: 0, samples: 0, stats: new Map()};
    // 報告はフック（frame）ごとに hook id と発生時刻を添える。RunLog の時刻は Python が受けた時刻で、
    // 複数 frame のフックが同じ口へ報告するため、どのフックの・いつの出来事かはこの 2 つで読む（#3104）。
    const hookId = Math.random().toString(36).slice(2, 10);
    const report = (event, detail) => {
        try {
            const payload = JSON.stringify(Object.assign({event, hook: hookId, at: new Date().toISOString()}, detail));
            Promise.resolve(window.__shepherdAudioEvent(payload)).catch(() => {});
        } catch (err) {}
    };
    const encode = (chunk) => {
        const bytes = new Uint8Array(chunk.buffer, chunk.byteOffset, chunk.byteLength);
        let b = '';
        for (let i = 0; i < bytes.length; i += 0x8000) {
            b += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
        }
        return btoa(b);
    };
    const enqueue = (chunk) => {
        if (!chunk.length) return;
        // 末尾の批量が未符号化で余裕があれば継ぎ足す。符号化済み（＝失敗して戻された）なら新しい批量。
        let tail = queue[queue.length - 1];
        if (!tail || tail.encoded !== null || tail.samples + chunk.length > MAX_BATCH) {
            tail = {chunks: [], samples: 0, encoded: null, failures: 0};
            queue.push(tail);
        }
        tail.chunks.push(chunk);
        tail.samples += chunk.length;
        pendingSamples += chunk.length;
        while (pendingSamples > MAX_PENDING && queue.length) {   // 列が空なら残りは送信中の分だけ
            const head = queue[0];
            const old = head.chunks.shift();
            head.samples -= old.length;
            head.encoded = null;
            if (!head.chunks.length) queue.shift();
            pendingSamples -= old.length;
            dropped.samples += old.length;
            dropped.last = new Date().toISOString();
            if (dropped.first === null) dropped.first = dropped.last;
        }
    };
    const reportDropped = () => {
        if (dropped.samples === dropped.reported) return;
        report('audio_chunk_dropped', {
            dropped: (dropped.samples - dropped.reported) / CHUNK,
            dropped_seconds: (dropped.samples - dropped.reported) / RATE,
            first_at: dropped.first,
            last_at: dropped.last,
        });
        dropped.reported = dropped.samples;
    };
    const pump = () => {
        if (inflight) return inflight;
        const batch = queue.shift();
        if (!batch) return null;
        inflight = (async () => {
            let ok = false;
            try {
                await null;   // 同期の throw も失敗として扱う（inflight の代入より後に動かす）
                if (batch.encoded === null) batch.encoded = batch.chunks.map(encode).join('|');
                await window.__shepherdAudioChunk(batch.encoded);
                ok = true;
            } catch (err) {
                const text = String(err);
                batch.failures += 1;
                // 同じ失敗の繰り返しは報告しない（毎刻み再送するので流れる）。文面が変わったら報告する。
                if (text !== lastError) report('audio_hook_error', {where: 'send', error: text});
                lastError = text;
                queue.unshift(batch);   // 符号化済みのまま先頭へ戻す。次の刻みで再送する
            }
            inflight = null;
            if (ok) {
                pendingSamples -= batch.samples;
                if (batch.failures) {
                    report('audio_hook_recovered', {attempts: batch.failures + 1, seconds: batch.samples / RATE});
                    lastError = null;
                }
                reportDropped();
                if (queue.length) pump();   // 未送信が残っていれば直ちに次へ。失敗は次の刻みまで待つ
            }
            return ok;
        })();
        return inflight;
    };
    // 取り出した音声（48 kHz mono）を 0.1 秒に刻んで送信列へ。MSTP と ScriptProcessor の共通の入口。
    // MSTP では 10 ms ごとに呼ばれるので、確保は 0.1 秒に 1 回だけにする。
    const ingest = (input) => {
        rate.samples += input.length;
        for (let i = 0; i < input.length;) {
            const n = Math.min(CHUNK - filled, input.length - i);
            accum.set(input.subarray(i, i + n), filled);
            filled += n;
            i += n;
            if (filled === CHUNK) {
                enqueue(accum);
                accum = new Float32Array(CHUNK);
                filled = 0;
            }
        }
        pump();
    };
    // 観測（#2264）: 取り出した量と実際に経過した時間、受信・デコード段の統計を間隔ごとに残す。
    // 音声が来なくても区間ごとに出す（止まった区間は produced_seconds = 0）。時間は実測の経過で、
    // タイマーの遅れはそのまま wall_seconds に出る。
    const reportRate = async () => {
        const now = performance.now();
        const wall = (now - rate.since) / 1000;
        report('audio_capture_rate', {
            produced_seconds: rate.samples / RATE, wall_seconds: wall, method, tracks: live.size,
        });
        rate.since = now;
        rate.samples = 0;
        const all = await Promise.all(pcs.map(pc => pc.getStats().catch(() => null)));   // null は閉じた接続
        for (const stats of all) {
            if (!stats) continue;
            for (const s of stats.values()) {
                if (s.type !== 'inbound-rtp' || s.kind !== 'audio') continue;
                const prev = rate.stats.get(s.id) || {};
                const diff = (key) => (s[key] || 0) - (prev[key] || 0);
                report('audio_rtp_stats', {
                    track_id: s.trackIdentifier || null,
                    total_samples_received: diff('totalSamplesReceived'),
                    concealed_samples: diff('concealedSamples'),
                    packets_lost: diff('packetsLost'),
                    jitter_buffer_delay: diff('jitterBufferDelay'),
                    wall_seconds: wall,
                });
                rate.stats.set(s.id, s);
            }
        }
    };
    const startRate = () => {
        if (rate.timer !== null) return;
        rate.since = performance.now();
        rate.timer = setInterval(() => { reportRate(); }, RATE_INTERVAL_MS);
    };
    const status = () => ({
        last_error: lastError,
        unsent_seconds: pendingSamples / RATE,
        dropped_seconds: dropped.samples / RATE,
    });
    window.__shepherdAudioStatus = status;
    const fail = (where, err) => {
        lastError = String(err);
        report('audio_hook_error', {where, error: lastError});
    };
    const ensureContext = () => {
        if (ctx) return true;
        try {
            ctx = new AudioContext({sampleRate: RATE});
            processor = ctx.createScriptProcessor(4096, 1, 1);
            sink = ctx.createGain();
            sink.gain.value = 0;
            sink.connect(ctx.destination);
            processor.connect(sink);
            processor.onaudioprocess = ev => {
                if (stopped || method !== 'script_processor') return;
                ingest(ev.inputBuffer.getChannelData(0));
            };
            return true;
        } catch (err) {
            // 共通の初期化の失敗。次のトラックで再び試みる。
            if (ctx) ctx.close().catch(() => {});
            ctx = processor = sink = undefined;
            fail('context', err);
            return false;
        }
    };
    // 1 個の mixer / 共通時計へ繋ぐ。別 track の到着で切断しない。失敗したらこの 1 本だけ諦める。
    const connectScriptProcessor = (track) => {
        if (sources.has(track)) return true;
        if (!ensureContext()) return false;
        try {
            const src = ctx.createMediaStreamSource(new MediaStream([track]));
            src.connect(processor);
            sources.set(track, src);
            return true;
        } catch (err) {
            fail('track', err);
            return false;
        }
    };
    // 読んでいる MSTP の reader を止める（切り替え・トラック終了・退出の共通の口）。drain なら、
    // 待ち行列に溜まっていてすぐ読める分を読み切ってから止める（すぐ読める frame は microtask で
    // 返るので、macrotask 1 回待てば読み切っている）。次の reader は retiring を待ってから読む。
    const stopMstp = (drain) => {
        const m = mstp;
        if (!m) return retiring;
        mstp = null;
        retiring = (async () => {
            if (drain) await new Promise(resolve => setTimeout(resolve, 0));
            m.done = true;
            try { await m.reader.cancel(); } catch (err) {}
            await m.loop;
        })();
        return retiring;
    };
    // AudioData（f32-planar）を全 plane 読んで平均し mono にする。
    let plane = new Float32Array(0);
    const takeFrame = (frame) => {
        const n = frame.numberOfFrames, channels = frame.numberOfChannels;
        const out = new Float32Array(n);
        if (channels === 1) {
            frame.copyTo(out, {planeIndex: 0, format: 'f32-planar'});
            return out;
        }
        if (plane.length !== n) plane = new Float32Array(n);
        for (let c = 0; c < channels; c++) {
            frame.copyTo(plane, {planeIndex: c, format: 'f32-planar'});
            for (let i = 0; i < n; i++) out[i] += plane[i];
        }
        for (let i = 0; i < n; i++) out[i] /= channels;
        return out;
    };
    // フック全体を ScriptProcessor に切り替える。以後 MSTP に戻らない。MSTP の未読分は捨てる。
    const switchToScriptProcessor = (reason, error) => {
        if (method === 'script_processor') return;
        const from = method;
        method = 'script_processor';
        stopMstp(false);
        for (const t of [...live]) {
            if (!connectScriptProcessor(t)) live.delete(t);
        }
        report('audio_hook_switched', {from, to: method, reason, error: error || null, tracks: live.size});
    };
    const startMstp = (track) => {
        let reader;
        try {
            reader = new MediaStreamTrackProcessor({track, maxBufferSize: MSTP_BUFFER}).readable.getReader();
        } catch (err) {
            switchToScriptProcessor('reader_error', String(err));
            return;
        }
        method = 'mstp';
        const m = {track, reader, done: false, loop: null};
        const previous = retiring;   // 前のトラックの読み切りが済んでから読む（順番を守る）
        mstp = m;
        m.loop = (async () => {
            await previous;
            try {
                while (!m.done) {
                    const {value, done} = await reader.read();
                    if (done) break;
                    if (m.done) { value.close(); break; }
                    if (value.sampleRate !== RATE) {
                        value.close();
                        switchToScriptProcessor('sample_rate', String(value.sampleRate));
                        break;
                    }
                    let samples;
                    try { samples = takeFrame(value); } finally { value.close(); }
                    ingest(samples);
                }
            } catch (err) {
                if (!m.done) switchToScriptProcessor('reader_error', String(err));
            }
        })();
    };
    window.__shepherdAudioFlush = async () => {
        stopped = true;
        await stopMstp(true);         // すぐ読める分は読み切ってから止める
        for (const src of sources.values()) src.disconnect();
        if (processor) {
            processor.onaudioprocess = null;
            processor.disconnect();
        }
        enqueue(accum.slice(0, filled));
        filled = 0;
        if (rate.timer !== null) {
            clearInterval(rate.timer);
            await reportRate();       // 終了時の端数の区間
        }
        // 音声の刻みが止まった後も、送信中の分と未送信を送り切る。2 回続けて失敗したら諦める。
        let failures = 0;
        for (let p = inflight || pump(); p; p = inflight || pump()) {
            if (await p) failures = 0;
            else if (++failures >= 2) break;
        }
        reportDropped();
        if (ctx) await ctx.close();
        return status();
    };
    const onTrack = (track) => {
        if (track.kind !== 'audio' || stopped || live.has(track)) return;
        live.add(track);
        if (method !== 'script_processor') {
            if (typeof MediaStreamTrackProcessor !== 'function') switchToScriptProcessor('unsupported');
            else if (live.size > 1) switchToScriptProcessor('two_live_tracks');
            else startMstp(track);
        } else if (!connectScriptProcessor(track)) {
            live.delete(track);
        }
        if (!live.has(track)) return;   // 繋げなかった（理由は audio_hook_error）
        startRate();
        // いつ・何本に・どの方式で繋がっているかを残す（#3104 / #2264。原因の判定はしない）。
        report('audio_track_attached', {tracks: live.size, track_id: track.id || null, method});
        track.addEventListener('ended', () => {
            if (!live.delete(track)) return;
            const src = sources.get(track);
            if (src) { src.disconnect(); sources.delete(track); }
            if (mstp && mstp.track === track) stopMstp(true);
            report('audio_track_ended', {tracks: live.size, track_id: track.id || null, method});
        }, {once: true});
    };
    const OrigRTC = window.RTCPeerConnection;
    window.RTCPeerConnection = function(...args) {
        const pc = new OrigRTC(...args);
        if (typeof pc.getStats === 'function') pcs.push(pc);
        pc.addEventListener('track', e => onTrack(e.track));
        return pc;
    };
    Object.assign(window.RTCPeerConnection, OrigRTC);
    window.RTCPeerConnection.prototype = OrigRTC.prototype;
})();
"""


# ---------------------------------------------------------------------------
# ブラウザ起動ヘルパ
# ---------------------------------------------------------------------------


_AVATAR_WIDTH, _AVATAR_HEIGHT = 640, 480


@contextlib.asynccontextmanager
async def _avatar_video(png: Path | None) -> AsyncIterator[Path | None]:
    """アバター PNG を Chromium の fake camera 用 y4m（1 フレーム）にし、ブラウザ終了後に消す（#2171）。

    外部の ffmpeg は使わず、同梱の Pillow と numpy で変換する。作れなければ ``None`` を返して
    Chromium 既定のフェイク映像で参加を続け、理由を ``avatar_fallback`` に残す。
    """
    video = None if png is None else _write_avatar_y4m(png)
    try:
        yield video
    finally:
        if video is not None:
            with contextlib.suppress(OSError):
                video.unlink(missing_ok=True)


def _write_avatar_y4m(png: Path) -> Path | None:
    """**素の ``png.exists()`` は意図した判断である**（#1640 AC-4）。

    ``Path.exists()`` は EPERM を握り潰さないので confined 経路では落ちるが、capture 経路（browser）は
    意図的に confined でない（``listen.py`` 参照）。**browser を confined 経路へ載せるときは、ここを合わせて直すこと。**
    """
    if not png.exists():
        _record_listen_event("avatar_fallback", level="warn", reason="avatar_missing", avatar=str(png))
        return None
    step = "read"
    try:
        from PIL import Image

        frame = _avatar_i420(Image.open(png))
        step = "write"
        with tempfile.NamedTemporaryFile(prefix="shepherd-avatar-", suffix=".y4m", delete=False) as f:
            f.write(f"YUV4MPEG2 W{_AVATAR_WIDTH} H{_AVATAR_HEIGHT} F15:1 Ip A1:1 C420jpeg\nFRAME\n".encode())
            f.write(frame)
    except Exception as e:  # noqa: BLE001 — アバターは参加を止める理由にしない。型と文面を残す
        _record_listen_event(
            "avatar_fallback",
            level="warn",
            reason="convert_failed",
            step=step,
            avatar=str(png),
            error_type=type(e).__name__,
            error=str(e),
        )
        return None
    video = Path(f.name)
    _record_listen_event("avatar_video_ready", level="info", avatar=str(png), video=str(video))
    return video


def _avatar_i420(image) -> bytes:
    """画像を 640x480 の白地に縦横比を保って中央に置き、I420（BT.601 limited）にする（透過は白・#2282）。"""
    import numpy as np
    from PIL import Image

    src = image.convert("RGBA")
    scale = min(_AVATAR_WIDTH / src.width, _AVATAR_HEIGHT / src.height)
    fg = src.resize((max(1, round(src.width * scale)), max(1, round(src.height * scale))), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (_AVATAR_WIDTH, _AVATAR_HEIGHT), (255, 255, 255, 255))
    canvas.alpha_composite(fg, ((_AVATAR_WIDTH - fg.width) // 2, (_AVATAR_HEIGHT - fg.height) // 2))
    r, g, b = np.moveaxis(np.asarray(canvas.convert("RGB"), dtype=np.float32), -1, 0)
    y = 16 + 0.256788 * r + 0.504129 * g + 0.097906 * b
    u = 128 - 0.148223 * r - 0.290993 * g + 0.439216 * b
    v = 128 + 0.439216 * r - 0.367788 * g - 0.071427 * b

    def half(c):
        return c.reshape(_AVATAR_HEIGHT // 2, 2, _AVATAR_WIDTH // 2, 2).mean(axis=(1, 3))

    return b"".join(np.clip(np.rint(p), 0, 255).astype(np.uint8).tobytes() for p in (y, half(u), half(v)))


def _make_chrome_user_data_dir() -> str:
    """外部プロトコルダイアログを抑制した Chrome プロファイルを一時ディレクトリに作成する。

    Chrome は Preferences JSON の protocol_handler.excluded_schemes で
    指定したスキームの「アプリで開く」ダイアログを表示しない。
    コマンドライン引数では抑制できないため、プロファイルで事前設定する。
    """
    tmp = tempfile.mkdtemp(prefix="shepherd-chrome-")
    default_dir = os.path.join(tmp, "Default")
    os.makedirs(default_dir)
    prefs = {
        "protocol_handler": {
            "excluded_schemes": {
                "msteams": True,
                "ms-teams": True,
                "zoommtg": True,
                "zoomus": True,
            }
        }
    }
    with open(os.path.join(default_dir, "Preferences"), "w") as f:
        json.dump(prefs, f)
    return tmp


def _chromium_args(avatar_video: Path | None, user_data_dir: str | None = None) -> list[str]:
    args = [
        "--disable-blink-features=AutomationControlled",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required",
    ]
    if not os.environ.get("PULSE_SINK"):
        # host: Audio interface を使わない（hijack 防止・並列対応）。
        # コンテナ内（PULSE_SINK あり）は再生音を PulseAudio null-sink に流して
        # monitor から取得するため付けない (#556)。
        args.append("--use-null-audio-device")
    if user_data_dir:
        args.append(f"--user-data-dir={user_data_dir}")
    if avatar_video is not None:
        args.append(f"--use-file-for-fake-video-capture={avatar_video}")
    return args


# 会議終了 → ブラウザクローズ時に Playwright が取り残す teardown ノイズの署名 (#807)。
# context.close()/browser.close() の瞬間、飛行中だった binding 応答や Playwright 内部の
# Channel.send タスクが接続断で一斉失敗する。TargetClosedError（クラス名一致）と、
# プレーン Exception で飛ぶ driver 切断（メッセージ一致）の 2 系統を拾う。
_PLAYWRIGHT_TEARDOWN_NOISE_SUBSTRINGS = (
    "Target page, context or browser has been closed",
    "Connection closed while reading from the driver",
)


def _is_playwright_teardown_noise(exc: BaseException) -> bool:
    """例外がブラウザクローズ後の Playwright 後始末ノイズか判定する (#807)。"""
    if type(exc).__name__ == "TargetClosedError":
        return True
    msg = str(exc)
    return any(s in msg for s in _PLAYWRIGHT_TEARDOWN_NOISE_SUBSTRINGS)


def _silence_playwright_teardown_noise(loop: asyncio.AbstractEventLoop) -> None:
    """ブラウザクローズ後に取り残される Playwright タスクの例外を握り潰す (#807)。

    会議キャプチャ・議事録・Slack 投稿は ``stop`` 到達時点で完了しており、
    退出（``_joined_session``）後の ``context.close()``/``browser.close()`` で
    飛行中タスクが ``TargetClosedError`` 化する。これらは誰も await しない
    fire-and-forget タスクで、GC 時（プロセス終了間際）に asyncio の既定ハンドラが
    1 件ずつ traceback を吐く。成果物に影響しないこの後始末ノイズだけを抑制し、
    それ以外の例外は従来どおり前段ハンドラ（既定）へ委譲する。

    復元はしない（ノイズは loop 終了間際の GC で出るため、復元すると抑制が効かない）。
    多重 install はハンドラの marker 属性で弾く（``stream`` は 1 run 内で複数回
    ブラウザを開き得る）。
    """
    previous = loop.get_exception_handler()
    if getattr(previous, "_shepherd_pw_noise_filter", False):
        return

    def handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        exc = context.get("exception")
        if exc is not None and _is_playwright_teardown_noise(exc):
            log.debug("suppressed playwright teardown noise: %s", exc)
            return
        if previous is not None:
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    handler._shepherd_pw_noise_filter = True  # type: ignore[attr-defined]
    loop.set_exception_handler(handler)


@contextlib.asynccontextmanager
async def _browser_context(*, headless: bool = True, avatar_png: Path | None = None, storage_state: Path | None = None):
    try:
        from playwright.async_api import async_playwright
    except ImportError as e:
        raise RuntimeError(
            "BrowserCapture には playwright が必要です。`uv sync --extra browser` を実行してください。"
        ) from e

    # ブラウザクローズ後に取り残される Playwright タスクの TargetClosedError 系
    # traceback を抑制する。全 capture 経路がこの context manager を通る (#807)。
    _silence_playwright_teardown_noise(asyncio.get_running_loop())

    async with _avatar_video(avatar_png) as avatar_video, async_playwright() as pw:
        launch_kwargs: dict = {}
        if os.environ.get("PULSE_SINK"):
            # コンテナ内: Playwright デフォルトの --mute-audio を外し、再生音を
            # PulseAudio null-sink に流す (#556)。null-sink は実デバイスに繋がらない
            # ため、外したことで host に音が漏れることはない。
            launch_kwargs["ignore_default_args"] = ["--mute-audio"]
        try:
            browser = await pw.chromium.launch(
                headless=headless,
                # Ctrl+Cはhostが停止要求へ変換する。Playwrightが先に閉じるとPCM末尾を失う。
                handle_sigint=False,
                args=_chromium_args(avatar_video),
                # host モード: --mute-audio はデフォルトで有効（Playwright のデフォルト引数）。
                # WebRTC の音声受信・処理は --mute-audio があっても動作する。
                # ignore_default_args に含めないことでホストのスピーカーに音が出ない。
                **launch_kwargs,
            )
        except Exception as e:
            # ブラウザ本体（Playwright chromium）未インストール。Playwright 更新で browser revision が変わると
            # 以前入れたブラウザが orphan 化し、ここが "Executable doesn't exist ... playwright install" で落ちる。
            # 決定論的な依存欠落で retry 不能なので、STT の未DLモデル(#799/#898)と同様に取得導線付きの
            # AudioSourceUnavailable にして terminal 経路（session.py の audio_source_unavailable）へ載せる
            # （#925。従来は生 Error → unknown 丸め → 無駄 retry → 「参加確定タイムアウト」誤誘導だった）。
            if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
                raise AudioSourceUnavailable(
                    "ブラウザ会議参加に必要な Playwright ブラウザ（chromium）が未インストールです。\n"
                    "→ uv run playwright install chromium （または make install）を実行してください。"
                ) from e
            raise
        # storage_state（Playwright 標準の cookie + origin storage の JSON）を渡すと
        # signed-in セッションを注入できる。Google Meet の signed-in join で使う (#1066)。
        # None（既定）なら従来どおりまっさらな context（Teams/Zoom は無変更）。
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
            permissions=["microphone", "camera"],
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            storage_state=str(storage_state) if storage_state else None,
        )
        await context.add_init_script(_STEALTH_SCRIPT)
        for origin in (
            "https://zoom.us",
            "https://app.zoom.us",
            "https://teams.microsoft.com",
            "https://teams.live.com",
            "https://meet.google.com",
        ):
            with contextlib.suppress(Exception):
                await context.grant_permissions(["microphone", "camera"], origin=origin)
        page = await context.new_page()
        try:
            yield context, page
        finally:
            await context.close()
            await browser.close()


# ---------------------------------------------------------------------------
# MeetingJoiner Strategy 実装
# 「参加して stop まで待つ」だけ。音声は一切知らない。
# ---------------------------------------------------------------------------

# graceful leave の上限。停止は task cancel 経由で届くため、退出操作はこの時間で
# 区切って best-effort で行う（docker stop の grace period 内に収める）。
_LEAVE_TIMEOUT = 8.0


async def _bounded_leave(leave_fn: Callable[..., Awaitable[None]], page) -> None:
    """退出を _LEAVE_TIMEOUT で区切って実行し、例外は握り潰す（teardown を止めない）。"""
    try:
        await asyncio.wait_for(leave_fn(page), timeout=_LEAVE_TIMEOUT)
    except asyncio.TimeoutError:
        log.warning("meeting leave timed out after %.0fs", _LEAVE_TIMEOUT)
    except Exception as e:
        log.debug("meeting leave skipped: %s", e)


async def _safe_leave(leave_fn: Callable[..., Awaitable[None]], page) -> None:
    """会議退出を best-effort で実行する。本関数は決して例外を送出しない。

    停止は session の task cancel 経由で届くため、退出は CancelledError 巻き戻し
    中に走る。素朴に await すると退出操作自体が再キャンセルされて完了しないので、
    退出は独立タスクにして ``shield`` で守り、自分がキャンセルされても退出タスクの
    完了を待ってから戻る（多重キャンセルにも耐えるようループする）。失敗しても
    ブラウザ teardown は続行する（最悪でも接続断になるだけで悪化しない）。
    """
    task = asyncio.ensure_future(_bounded_leave(leave_fn, page))
    while True:
        try:
            await asyncio.shield(task)
            return
        except asyncio.CancelledError:
            if task.done():
                return  # 退出は完了済み。自分のキャンセルは finally 後に伝播する
            # 退出タスクは shield で生存中。完了するまで待ち直す。
            continue


@contextlib.asynccontextmanager
async def _joined_session(
    joiner: TeamsSession | ZoomSession | GoogleMeetSession,
    page,
    *,
    on_joined: Callable[[], None] | None = None,
) -> AsyncIterator[None]:
    """会議への参加と退出を対で所有する単一の不変則 (#688)。

    全 capture 経路（``TeamsSession.join`` / ``ZoomSession.join`` /
    ``WebRTCBrowserCapture.stream``）はこの context manager を通る。退出が join
    経路ごとに重複・欠落していたために host(WebRTC) 経路が ``_join_page`` 直呼びで
    退出を踏み外し、幽霊参加者を残していた (#688)。所有権を 1 箇所へ集約して
    「ブラウザを閉じる前に必ず明示退出する」を構造的に保証する。
    """
    try:
        await joiner._join_page(page, on_joined=on_joined)
        yield
    finally:
        # 停止は session の task cancel 経由で届く。ブラウザを閉じる前に会議から
        # 明示退出して幽霊参加者を残さない (#556, #688)。
        await _safe_leave(joiner._leave_meeting, page)
        joiner._page = None


class TeamsSession:
    """Teams Web Client への匿名ゲスト参加 (MeetingJoiner Strategy)。

    自前でブラウザ context を管理し、join(stop) で参加 → stop まで待機 → 退出する。
    音声キャプチャには一切関知しない。
    """

    def __init__(
        self,
        url: str,
        *,
        display_name: str = _DEFAULT_DISPLAY_NAME,
        consent_message: str = _CONSENT_MESSAGE,
        headless: bool = True,
        avatar_png: Path | None = _DEFAULT_AVATAR,
    ) -> None:
        self._url = url
        self._display_name = display_name
        self._consent_message = consent_message
        self._headless = headless
        self._avatar_png = avatar_png
        self._page = None  # _join_page() 完了後〜退出までの間だけ有効
        self._chat_lock = asyncio.Lock()

    PLATFORM = "teams"

    @staticmethod
    def matches(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return "teams.microsoft.com" in host or "teams.live.com" in host

    @staticmethod
    def name_part(name: str) -> str:
        """参加者名に添える人名を Teams の表示名検証規則に合わせる (#1965, #3665)。

        許可外の文字（日本語・括弧など）を取り除き、空白を畳む。全部落ちたら空文字（使えない）を返す。
        """
        return " ".join(_TEAMS_DISPLAY_NAME_DISALLOWED.sub("", name).split())

    @staticmethod
    def _to_light_meetings_url(invite_url: str) -> str | None:
        """招待 URL から prejoin 直行 URL（``light-meetings/launch``）を組み立てる (#2230)。

        Teams の ``/meet/<code>?p=<passcode>`` は本来 launcher → v2 → launcher(2 段目) →
        light-meetings の 3 段 redirect を経て prejoin に着く。redirect 判断は Teams 側
        （ExperienceLoader と ECS の feature flag）が持つため doggies から制御も観測もできず、
        2026-08 以降 2 段目か v2 で 30 秒 navigation が止まる間欠障害を 5 attempt 踏んでいる。
        最終到達点の URL を自分で組み立てて直行すれば、その判断ごと飛ばせる。Zoom の
        ``_to_web_client_url`` が launcher を飛ばしているのと同じ形。

        ``coords`` が prejoin 描画の要で、``base64(JSON{meetingUrl, meetingCode, passcode})``。
        ``correlationId`` / ``deeplinkId`` は Teams 側のログ相関用で値の妥当性は要求されない
        （uuid4 を都度生成する）。2026-09-19 の headless probe で redirect ゼロ・3.0 秒で
        prejoin 到達を 3/3 確認した構成。

        組み立てられない URL（``/l/meetup-join/`` 形式は coords の形が未確認、``teams.live.com``
        は別サービス）では ``None`` を返し、呼び元は従来の launcher 経路を使う。
        """
        parsed = urlparse(invite_url)
        if (parsed.hostname or "").lower() != "teams.microsoft.com":
            return None
        m = re.fullmatch(r"/meet/([^/]+)", parsed.path)
        if not m:
            return None
        code = m.group(1)
        passcode = parse_qs(parsed.query).get("p", [""])[0]
        if not passcode:
            return None
        coords = base64.b64encode(
            json.dumps({"meetingUrl": invite_url, "meetingCode": code, "passcode": passcode}).encode()
        ).decode()
        query = urlencode(
            {
                "p": passcode,
                "anon": "true",
                "launchAgent": "join_launcher_web",
                "lightExperience": "true",
                "correlationId": str(uuid.uuid4()),
                "agent": "web",
                "coords": coords,
                "deeplinkId": str(uuid.uuid4()),
            }
        )
        return f"https://{parsed.hostname}/light-meetings/launch?{query}"

    async def join(
        self,
        stop: asyncio.Event,
        on_joined: Callable[[], None] | None = None,
    ) -> None:
        async with _browser_context(headless=self._headless, avatar_png=self._avatar_png) as (_, page):
            async with _joined_session(self, page, on_joined=on_joined):
                await stop.wait()

    async def _leave_meeting(self, page) -> None:
        """Teams 会議から明示退出する（ツールバー自動非表示に備え force クリック）。"""
        log.info("Teams: leaving meeting…")
        leave_btn = page.locator(
            '[data-tid="hangup-main-btn"], #hangup-button, button[aria-label*="退出"], button[aria-label*="Leave"]'
        ).first
        await leave_btn.click(timeout=3_000, force=True)
        log.info("Teams: left meeting")
        runlog = current_runlog()
        assert runlog is not None  # listen は常に with RunLog(...) 内で動く
        runlog.event_sync("bot_left", stage="listen", platform="teams")

    async def _join_page(self, page, on_joined: Callable[[], None] | None = None) -> None:
        # click 前区間（goto〜「今すぐ参加」click）の bare 例外を evidence + phase 付きの
        # JoinFailed へ変換する制御は 3 provider 共通なので run_pre_click に集約している
        # (#2231, #2236)。click 後の窓（音声ダイアログ〜confirm_join）は #894 の担当。
        await run_pre_click(page, provider="teams", prejoin_and_click=lambda: self._prejoin_and_click(page))
        await self._post_click(page, on_joined)

    async def _goto_direct_prejoin(self, page) -> bool:
        """light-meetings 直行 URL で prejoin に着けたら ``True`` を返す (#2230)。

        Teams の 3 段 redirect を飛ばす主経路。組み立てられない URL 形式か、名前欄が
        ``_TEAMS_DIRECT_PREJOIN_TIMEOUT_MS`` 以内に出なければ ``False`` を返し、呼び元が
        launcher 経路へ落とす。どちらの結末も ``join_direct_url`` として残す — 直行が効いて
        いるのか毎回 fallback しているのかは、Teams 側の仕様変更を検知する唯一の観測点になる。

        ``goto`` 自体の失敗（ネットワーク断等）は fallback せずそのまま送出する。launcher URL
        でも同じく失敗するはずで、隠すと原因が 1 段遠くなるため。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        direct = self._to_light_meetings_url(self._url)
        if direct is None:
            emit_direct_url_outcome("teams", reason="fallback_unsupported_url", url=None, elapsed_ms=0)
            return False

        started = time.monotonic()
        log.info("Teams: navigating direct to light-meetings/launch")
        await page.goto(direct, wait_until="domcontentloaded", timeout=30_000)
        name_input = page.locator(_TEAMS_PREJOIN_MARKERS["name_input"]).first
        try:
            await name_input.wait_for(state="visible", timeout=_TEAMS_DIRECT_PREJOIN_TIMEOUT_MS)
            reason = "prejoin_visible"
        except PWTimeout:
            log.warning("Teams: direct light-meetings URL did not render prejoin; falling back to launcher")
            reason = "fallback_prejoin_absent"
        emit_direct_url_outcome(
            "teams", reason=reason, url=direct, elapsed_ms=int((time.monotonic() - started) * 1_000)
        )
        return reason == "prejoin_visible"

    async def _goto_launcher_prejoin(self, page) -> None:
        """従来の launcher 経路で prejoin に着く（直行が使えないときの fallback）(#689)。"""
        log.info("Teams: navigating to %s", redact_meeting_url(self._url))
        # goto 失敗は click 前 ＝ pre_click（冪等）。例外はそのまま送出され retry 対象。
        await page.goto(self._url, wait_until="domcontentloaded", timeout=30_000)

        # prejoin race: continue-browser と name_input を同時に待つ。continue-browser が
        # 勝てば click してから name_input を待つ。どちらも出なければ pre_click 失敗（retry 可）。
        # 旧コードの 10s 不在ペナルティ（現象#2）がこの race で消える。
        race_started = time.monotonic()
        won = await _race_markers(page, _TEAMS_PREJOIN_MARKERS, timeout_ms=_PREJOIN_RACE_CEILING_MS)
        # 勝者・経過時間・決着時点の URL を残す。「勝者が name_input なら直後の wait は即通る」
        # という消去法での推定を、RunLog の 1 行に置き換える (#2231)。
        emit_prejoin_race(
            "teams",
            winner=won,
            elapsed_ms=int((time.monotonic() - race_started) * 1_000),
            url=page_url(page),
        )
        if won is None:
            raise await fail_prejoin(page, provider="teams")
        if won == "continue_browser":
            await page.locator(_TEAMS_PREJOIN_MARKERS["continue_browser"]).first.click()

        name_input = page.locator(_TEAMS_PREJOIN_MARKERS["name_input"]).first
        await name_input.wait_for(state="visible", timeout=_PREJOIN_RACE_CEILING_MS)

    async def _prejoin_and_click(self, page) -> None:
        """prejoin 到達 → 表示名 fill → 「今すぐ参加」click までの click 前区間 (#2231)。

        prejoin への到達は 2 経路ある (#2230): light-meetings 直行 URL（redirect ゼロ）を
        まず試し、名前欄が出なければ従来の launcher 経路（goto → marker race → 続行 click）へ
        落とす。どちらで着いても以降の手順は同じ。

        この区間の失敗はすべて冪等（``_join_page`` の再実行が幽霊 Bot を生まない）。呼び元が
        例外を ``JoinFailed(phase="pre_click")`` へ正規化する。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        # prejoin の壁時計は「最初の goto から名前欄が埋まるまで」を測る。#2230 以前は最初の
        # goto を含めていなかったが、直行 / launcher のどちらで着いたかを跨いで比べられる方を採る。
        prejoin_started = time.monotonic()
        if not await self._goto_direct_prejoin(page):
            await self._goto_launcher_prejoin(page)

        name_input = page.locator(_TEAMS_PREJOIN_MARKERS["name_input"]).first
        display_name = teams_display_name(self._display_name)
        if display_name != self._display_name:
            # 規則違反の表示名は Teams に拒否され参加ボタンが enable されない (#1965)。黙って
            # 変えず RunLog に残す（利用者が「名前が違う」と気づける）。
            log.warning("Teams: display name sanitized %r -> %r", self._display_name, display_name)
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "display_name_sanitized",
                    stage="listen",
                    level="warning",
                    platform="teams",
                    requested=self._display_name,
                    applied=display_name,
                )
        await name_input.fill(display_name)
        emit_join_phase("teams", "prejoin", int((time.monotonic() - prejoin_started) * 1_000))

        # マイクを OFF にしてから参加する (#581)。トグルが見つからない・操作に
        # 失敗しても join は続行する（Teams の DOM 更新への耐性。best-effort）。
        try:
            mic_toggle = page.locator('[data-tid="toggle-mute"]').first
            await mic_toggle.wait_for(state="visible", timeout=2_000)
            mic_on = await mic_toggle.evaluate(
                "el => el.checked === true || el.getAttribute('aria-checked') === 'true'"
            )
            if mic_on:
                await mic_toggle.click(timeout=2_000)
                log.info("Teams: mic muted on prejoin")
        except Exception as e:
            log.debug("Teams: could not mute mic on prejoin: %s", e)

        join_btn = page.locator(
            '[data-tid="prejoin-join-button"], button:has-text("今すぐ参加"), button:has-text("Join now")'
        ).first
        await join_btn.wait_for(state="visible", timeout=10_000)
        # visible と enabled を分けて待つ。disabled のまま enable されない（表示名の検証エラー等）
        # ときは、bare な click timeout に飲ませず画面上の理由を読んで分類する (#1965)。
        try:
            await join_btn.click(timeout=_TEAMS_JOIN_BUTTON_ENABLED_TIMEOUT_MS)
        except PWTimeout as e:
            if await join_btn.evaluate("b => b.disabled") is not True:
                raise  # disabled 以外の理由（detach 等）は従来どおり伝播
            detail: dict = {}
            with contextlib.suppress(Exception):
                detail = await page.evaluate(_TEAMS_JOIN_DISABLED_DETAIL_JS)
            raise await fail_join_button_disabled(
                page, provider="teams", detail=json.dumps(detail, ensure_ascii=False)
            ) from e

    async def _post_click(self, page, on_joined: Callable[[], None] | None) -> None:
        """「今すぐ参加」click 後の区間（音声ダイアログ〜参加確定）(#2231)。

        ここから先は非冪等（再実行すると 2 匹目が入室しうる #688 ②）。click 前区間の
        ``pre_click`` 変換枠にこの区間を巻き込むと、post_click の失敗が retry 可に化けるため、
        メソッドとして切り出して try の外に置いている。この区間の bare 例外を
        ``JoinFailed(post_click)`` へ正規化するのは #894 の担当。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        # audio dialog（best-effort）。出なくても join は進行する。
        with contextlib.suppress(PWTimeout):
            radio = page.locator(
                'input[type="radio"][aria-label="コンピューターの音声"], '
                'input[type="radio"][aria-label*="Computer audio" i]'
            ).first
            await radio.wait_for(state="attached", timeout=5_000)
            await page.evaluate("el => el.click()", await radio.element_handle())
            join_btn2 = page.locator('button:has-text("今すぐ参加"), button:has-text("Join now")').first
            await join_btn2.wait_for(state="visible", timeout=5_000)
            await join_btn2.click()

        # post-click race（現象#1 是正）: joined marker が勝ったときだけ bot_joined +
        # on_joined を発火する ground truth ゲート。lobby が勝ったら admit 待機、
        # None なら terminal probe で reason を分類する (#664)。
        await confirm_join(
            page,
            provider="teams",
            joined_markers=_TEAMS_JOINED_MARKERS,
            lobby_markers=_TEAMS_LOBBY_MARKERS,
            terminal_markers=_TEAMS_TERMINAL_MARKERS,
            on_joined=on_joined,
        )
        log.info("Teams: joined (marker confirmed)")
        self._page = page
        # consent はベストエフォート: 送信できなくても join は継続する。
        with contextlib.suppress(Exception):
            await self._send_chat(page, self._consent_message)

    async def post_chat(self, text: str, html: str | None = None) -> None:
        """Meeting Chat へ任意テキストを投稿する。会議参加中のみ有効。

        ``html`` を渡すと contenteditable へのリッチ paste を試み、失敗時は
        ``text`` の plain 投稿に fallback する。送信に失敗した場合は例外を送出し、
        呼び出し側（domain の ``_safe_meeting_chat_post``）が soft-fail として
        ``meeting_chat_post_failed`` を RunLog に記録する。
        """
        page = self._page
        if page is None:
            log.warning("Teams: post_chat skipped (not in meeting)")
            return
        async with self._chat_lock:
            await self._send_chat(page, text, html)

    async def _send_chat(self, page, text: str, html: str | None = None) -> None:
        """Meeting Chat へ 1 メッセージ送信する。

        パネルが既に開いていればトグルは押さない（押すと閉じて送信が落ちるため）。
        Enter は ``page.keyboard`` ではなく composer locator に直接送る。前者は
        フォーカス中の要素に送るため、パネルが既に開いていてトグルを押さない
        2 件目以降は composer にフォーカスが当たらず送信が落ちていた (#669)。
        Enter で submit されなければ送信ボタンを明示クリックして fallback する。
        rich-HTML paste 後の CKEditor 5 では Enter が submit に効かず composer が
        空に戻らない（advice 投稿が全失敗していた #768）ため、Enter に依存しない
        送信経路を併設する。送信後に composer が空に戻ったかで成否を判定し、未送信
        なら 1 回リトライする。2 回試みても送れなければ例外を送出する（呼び出し側が
        soft-fail 処理する）。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        last_error: Exception = RuntimeError("Teams: could not send chat message")
        for attempt in range(2):
            try:
                chat_input = await self._ensure_chat_panel_open(page)
                with contextlib.suppress(Exception):
                    await chat_input.scroll_into_view_if_needed(timeout=2_000)
                if not (html and await self._paste_html(chat_input, html)):
                    await chat_input.fill(text)
                # composer を focus してから Enter を送る（#669）。Locator.press は
                # 対象要素を focus してからキーを発火するため、フォーカス状態に依存しない。
                await chat_input.press("Enter")
                if await self._composer_cleared(chat_input):
                    log.info("Teams: chat message sent")
                    return
                # Enter が submit に効かない（CKEditor 5 の rich-HTML paste 後など #768）。
                # 送信ボタンを明示クリックして Enter 非依存で submit する。
                if await self._click_send_button(page) and await self._composer_cleared(chat_input):
                    log.info("Teams: chat message sent (send button fallback)")
                    emit_teams_send_degraded()
                    return
                last_error = RuntimeError("composer not cleared after Enter")
                log.warning("Teams: send not confirmed (attempt %d/2)", attempt + 1)
            except PWTimeout as e:
                last_error = e
                log.warning("Teams: send attempt %d/2 failed: %s", attempt + 1, e)
        # 2 回試みても送れなかった。次の再発時に live 実機調査なしで selector を確定できるよう、
        # 現行 DOM の composer / 送信ボタン候補を RunLog に残す（#772）。診断は best-effort で、
        # 元エラーは必ず伝播させる。
        await dump_teams_send_diagnostics(
            page, "composer_timeout" if isinstance(last_error, PWTimeout) else "not_cleared"
        )
        raise last_error

    @staticmethod
    async def _click_send_button(page) -> bool:
        """Meeting Chat の送信ボタンをクリックする（Enter が submit に効かない #768 対策）。

        Teams Web の送信ボタンは版により ``data-tid`` / ``aria-label`` が揺れるため
        複数候補を試す。クリックできれば True、ボタンを掴めなければ False を返し、
        呼び出し側はそのまま未送信扱い（リトライ / 例外）に進む。
        """
        send_btn = page.locator(
            '[data-tid="newMessageCommands-send"], [data-tid="sendMessageCommandButton"], '
            'button[name="send"], button[aria-label*="送信"], button[aria-label*="Send"]'
        ).first
        try:
            await send_btn.click(timeout=2_000)
            return True
        except Exception as e:  # noqa: BLE001  (掴めなければ未送信扱いに委ねる)
            log.warning("Teams: send button click failed: %s", e)
            return False

    async def _ensure_chat_panel_open(self, page):
        """チャット入力欄を可視にして Locator を返す（冪等）。

        ``is_visible()`` の単発判定ではなく ``wait_for`` で再クエリして可視を確認する。
        既に開いていればトグルを押さない（chat-button はトグルで、開いている時に
        押すとパネルを閉じて以降の送信が落ちるため #597）。可視にならないときだけ
        chat-button を押して開く。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        # 2026-06 時点の Teams Web は CKEditor 5 の contenteditable div（`data-tid="ckeditor"`、
        # placeholder="メッセージを入力"、role="textbox"）。旧 `chat-input` / aria-label 依存は
        # 現行 DOM に無く（#713 のライブ実機調査で確認）、ckeditor / placeholder / role へ更新。
        chat_input = page.locator(
            '[data-tid="ckeditor"], [contenteditable="true"][placeholder*="メッセージ"], '
            '[role="textbox"][contenteditable="true"], [data-tid="chat-input"]'
        ).first
        try:
            await chat_input.wait_for(state="visible", timeout=2_000)
            return chat_input
        except PWTimeout:
            pass
        chat_btn = page.locator(
            '[data-tid="chat-button"], button[aria-label*="チャット"], button[aria-label*="Chat"]'
        ).first
        await chat_btn.wait_for(state="visible", timeout=5_000)
        await chat_btn.click()
        await chat_input.wait_for(state="visible", timeout=5_000)
        return chat_input

    @staticmethod
    async def _composer_cleared(chat_input) -> bool:
        """Enter 後に composer が空に戻ったか（= 送信されたか）を確認する。

        textarea / input は ``value``、contenteditable は ``innerText`` を見る。
        最大 ~2 秒ポーリングし、空になれば送信成功とみなす。
        """
        for _ in range(10):
            try:
                content = await chat_input.evaluate("el => (el.value !== undefined ? el.value : el.innerText) || ''")
            except Exception:
                return False
            if not str(content).strip():
                return True
            await asyncio.sleep(0.2)
        return False

    @staticmethod
    async def _paste_html(chat_input, html: str) -> bool:
        """contenteditable へ HTML を paste イベントで投入する。

        Teams のエディタは paste handler が text/html を解釈して bold / 箇条書き
        などを保持する。fill() は plain text しか流せないため、リッチ表示には
        この経路を使う。投入結果が空なら False を返し、呼び出し側が plain に
        fallback する。
        """
        try:
            await chat_input.evaluate(
                """(el, html) => {
                    el.focus();
                    const dt = new DataTransfer();
                    dt.setData('text/html', html);
                    el.dispatchEvent(new ClipboardEvent('paste', {
                        clipboardData: dt, bubbles: true, cancelable: true,
                    }));
                }""",
                html,
            )
            content = (await chat_input.inner_text()).strip()
            if not content:
                log.warning("Teams: HTML paste produced empty input, falling back to plain text")
                return False
            return True
        except Exception as e:
            log.warning("Teams: HTML paste failed (%s), falling back to plain text", e)
            return False


# Zoom Web Client (app.zoom.us/wc) のチャット入力欄 selector。
# 現行 Zoom Web のチャット composer は TipTap/ProseMirror の contenteditable div で、
# aria-label も placeholder も role も持たない（実機 #601 の `_dump_chat_diagnostics`
# 出力で確認: `div.tiptap.ProseMirror[contenteditable="true"]`）。これを先頭に置き、
# 旧 Zoom Web 向けの textarea / aria-label 版を fallback として残す（`.first` が DOM 順で
# 拾う）。Zoom 側の更新で再び外れたときは `_dump_chat_diagnostics` が実 DOM 候補を RunLog
# に残すので、ログを見て本 selector を更新する。
_ZOOM_CHAT_COMPOSER_SELECTOR = (
    'div.ProseMirror[contenteditable="true"], div.tiptap[contenteditable="true"], '
    'textarea[placeholder*="メッセージ"], textarea[placeholder*="message" i], '
    'div[contenteditable="true"][aria-label*="chat" i], '
    'div[contenteditable="true"][aria-label*="メッセージ"]'
)


class ZoomSession:
    """Zoom Web Client への匿名ゲスト参加 (MeetingJoiner Strategy)。"""

    def __init__(
        self,
        url: str,
        *,
        display_name: str = _DEFAULT_DISPLAY_NAME,
        consent_message: str = _CONSENT_MESSAGE,
        headless: bool = True,
        avatar_png: Path | None = _DEFAULT_AVATAR,
    ) -> None:
        self._url = url
        self._display_name = display_name
        self._consent_message = consent_message
        self._headless = headless
        self._avatar_png = avatar_png
        self._page = None  # _join_page() 完了後〜退出までの間だけ有効
        self._chat_lock = asyncio.Lock()

    PLATFORM = "zoom"

    @staticmethod
    def matches(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return "zoom.us" in host

    @staticmethod
    def name_part(name: str) -> str:
        """参加者名に添える人名。Zoom には Teams のような文字の規則が無いので、そのまま使う (#3665)。"""
        return name

    @staticmethod
    async def _controls_frame(page, timeout: float = 15.0):
        """会議 UI（ミュート/退出/チャット）を含むフレームを返す (#556)。

        新しい Zoom Web Client は会議 UI を ``iframe#webclient`` ではなく
        ``app.zoom.us/wc/...`` フレーム（多くは main frame）に描画する。URL に
        ``/wc/`` を含むフレームを探し、見つからなければ main frame を返す。
        """
        for _ in range(int(timeout * 2)):
            for fr in page.frames:
                if "/wc/" in fr.url:
                    return fr
            await asyncio.sleep(0.5)
        return page.main_frame

    @staticmethod
    def _to_web_client_url(invite_url: str) -> str:
        parsed = urlparse(invite_url)
        m = re.search(r"/(?:j|wc)/(\d+)(?:/join)?", parsed.path)
        if not m:
            # 招待 URL を本文に載せない。この例外は run_pre_click → fail_pre_click_exception 経由で
            # join_failed.detail にそのまま入るため、載せると url= を伏せても detail= に passcode が
            # 残る（#2237 意思決定 8）。どの URL かは同じ run の listen_start で読める。
            raise ValueError("Zoom の meeting ID を招待 URL から取得できません（/j/<id> か /wc/<id> の形式が要ります）")
        meeting_id = m.group(1)
        pwd = parse_qs(parsed.query).get("pwd", [""])[0]
        new_query = f"pwd={pwd}" if pwd else ""
        return f"https://{parsed.hostname}/wc/{meeting_id}/join?{new_query}"

    async def join(
        self,
        stop: asyncio.Event,
        on_joined: Callable[[], None] | None = None,
    ) -> None:
        async with _browser_context(headless=self._headless, avatar_png=self._avatar_png) as (_, page):
            async with _joined_session(self, page, on_joined=on_joined):
                await stop.wait()

    async def _leave_meeting(self, page) -> None:
        """Zoom 会議から明示退出する（退出ボタン → 確認ダイアログ）。

        ツールバーは自動で隠れるため可視待ちはせず force クリックする。
        """
        log.info("Zoom: leaving meeting…")
        frame = await self._controls_frame(page)
        leave_btn = frame.locator('button[aria-label="退出"], button[aria-label="Leave"]').first
        await leave_btn.click(timeout=3_000, force=True)
        # 確認ダイアログ（"ミーティングを退出" / "Leave Meeting"）。aria-label が無いことが
        # 多いので text マッチで拾う。
        confirm = frame.locator('button:has-text("ミーティングを退出"), button:has-text("Leave Meeting")').last
        with contextlib.suppress(Exception):
            await confirm.click(timeout=3_000, force=True)
        log.info("Zoom: left meeting")
        runlog = current_runlog()
        assert runlog is not None  # listen は常に with RunLog(...) 内で動く
        runlog.event_sync("bot_left", stage="listen", platform="zoom")

    async def _join_page(self, page, on_joined: Callable[[], None] | None = None) -> None:
        # click 前区間（goto〜Join click）の bare 例外変換は Teams と共通の run_pre_click に
        # 集約している (#2236, #2231)。click 後の窓（confirm_join 以降）は #894 の担当。
        await run_pre_click(page, provider="zoom", prejoin_and_click=lambda: self._prejoin_and_click(page))
        await self._post_click(page, on_joined)

    async def _prejoin_and_click(self, page) -> None:
        """goto 〜 名前欄 fill 〜 Join click までの click 前区間 (#2236)。

        この区間の失敗はすべて冪等（``_join_page`` の再実行が幽霊 Bot を生まない）。呼び元が
        例外を ``JoinFailed(phase="pre_click")`` へ正規化する。
        """
        web_url = self._to_web_client_url(self._url)
        log.info("Zoom: navigating to %s", redact_meeting_url(web_url))
        # goto 失敗は click 前 ＝ pre_click（冪等）。例外はそのまま送出され retry 対象。
        await page.goto(web_url, wait_until="domcontentloaded", timeout=30_000)

        # prejoin race: ランディング（アプリ/ブラウザ選択）の join_browser と name_input を
        # 同時に待つ。join_browser が勝てば click してから name_input を待つ。どちらも出
        # なければ pre_click 失敗（retry 可）。旧コードの 5s 不在ペナルティ（現象#2）が消える。
        prejoin_started = time.monotonic()
        won = await _race_markers(page, _ZOOM_PREJOIN_MARKERS, timeout_ms=_PREJOIN_RACE_CEILING_MS)
        # 勝者・経過時間・決着時点の URL を残す（Teams #2231 と同じ観測点 #2236）。
        emit_prejoin_race(
            "zoom",
            winner=won,
            elapsed_ms=int((time.monotonic() - prejoin_started) * 1_000),
            url=page_url(page),
        )
        if won is None:
            raise await fail_prejoin(page, provider="zoom", terminal_markers=_ZOOM_PREJOIN_TERMINAL_MARKERS)
        if won == "join_browser":
            await page.locator(_ZOOM_PREJOIN_MARKERS["join_browser"]).first.click()
            log.info("Zoom: clicked 'Join from browser'")

        # 名前入力フォームを待つ。
        # app.zoom.us にリダイレクト後も同じ構造のため、visible な text input を広めに取る。
        name_input = page.locator(_ZOOM_PREJOIN_MARKERS["name_input"]).first
        await name_input.wait_for(state="visible", timeout=_PREJOIN_RACE_CEILING_MS)
        await name_input.fill(self._display_name)
        emit_join_phase("zoom", "prejoin", int((time.monotonic() - prejoin_started) * 1_000))

        join_btn = page.locator('button#joinBtn, button:has-text("参加"), button:has-text("Join")').first
        await join_btn.wait_for(state="visible", timeout=10_000)
        await join_btn.click()

    async def _post_click(self, page, on_joined: Callable[[], None] | None) -> None:
        """Join click 後の区間（会議 UI 確認〜mute〜consent 送信）(#2236)。

        非冪等・try の外に置く理由は ``TeamsSession._post_click`` と同じ（#688 ②, #894）。
        """
        # post-click race（現象#1 是正）: 会議 UI フレーム（app.zoom.us/wc）を掴み、mic
        # marker が勝ったときだけ bot_joined + on_joined を発火する ground truth ゲート。
        # lobby/terminal は実機確認後に追加 (#664/#630)。
        frame = await self._controls_frame(page)
        await confirm_join(
            frame,
            provider="zoom",
            joined_markers=_ZOOM_JOINED_MARKERS,
            on_joined=on_joined,
        )
        log.info("Zoom: joined (marker confirmed)")
        self._page = page
        await self._mute_mic(frame)
        # consent はベストエフォート: 送信できなくても join は継続する。
        with contextlib.suppress(Exception):
            await self._send_chat(page, frame, self._consent_message)

    # マイクボタン: 未ミュート時 aria-label="mute my microphone"、ミュート済みは
    # "unmute my microphone"（UI 言語に関わらず英語 aria-label・実 DOM で確認 #556）。
    # marker 表 _ZOOM_JOINED_MARKERS["mic"] と同一値（join_lifecycle.py、重複回避のため参照）。
    _MIC_SELECTOR = _ZOOM_JOINED_MARKERS["mic"]

    async def _mute_mic(self, frame) -> None:
        """参加後すぐマイクをミュートする (#556)。失敗しても join は続行。

        未ミュート状態（aria-label="mute my microphone"）のときだけ押す。ツールバーは
        自動で隠れるため force クリックする。
        """
        try:
            runlog = current_runlog()
            assert runlog is not None  # listen は常に with RunLog(...) 内で動く
            mic_btn = frame.locator(self._MIC_SELECTOR).first
            label = (await mic_btn.get_attribute("aria-label", timeout=5_000)) or ""
            if "unmute" in label.lower():
                log.info("Zoom: mic already muted")
                runlog.event_sync("bot_muted", stage="listen", platform="zoom")
                return
            await mic_btn.click(timeout=3_000, force=True)
            log.info("Zoom: muted mic")
            runlog.event_sync("bot_muted", stage="listen", platform="zoom")
        except Exception as e:
            log.warning("Zoom: could not mute mic: %s", e)

    async def post_chat(self, text: str, html: str | None = None) -> None:
        """Meeting Chat へ任意テキストを投稿する。会議参加中のみ有効。

        Zoom のチャット入力は textarea（plain text 専用）のため ``html`` は使わない。
        送信に失敗した場合は例外を送出し、呼び出し側（domain の
        ``_safe_meeting_chat_post``）が soft-fail として ``meeting_chat_post_failed``
        を RunLog に記録する。
        """
        page = self._page
        if page is None:
            log.warning("Zoom: post_chat skipped (not in meeting)")
            return
        async with self._chat_lock:
            frame = await self._controls_frame(page)
            await self._send_chat(page, frame, text)

    async def _send_chat(self, page, frame, text: str) -> None:
        """Meeting Chat へ 1 メッセージ送信する。

        パネルが既に開いていればトグルは押さない（押すと閉じて送信が落ちるため #597）。
        Enter は ``page.keyboard`` ではなく composer locator に直接送る。前者は
        フォーカス中の要素に送るため、パネルが既に開いていてトグルを押さない
        2 件目以降は composer にフォーカスが当たらず送信が落ちていた (#672, #669)。
        送信後に composer が空に戻ったかで成否を判定し、未送信なら 1 回リトライする。
        2 回試みても送れなければ例外を送出する（呼び出し側が soft-fail 処理する）。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        last_error: Exception = RuntimeError("Zoom: could not send chat message")
        for attempt in range(2):
            try:
                chat_input = await self._ensure_chat_panel_open(frame)
                with contextlib.suppress(Exception):
                    await chat_input.scroll_into_view_if_needed(timeout=2_000)
                await chat_input.fill(text)
                # composer を focus してから Enter を送る（#672）。Locator.press は
                # 対象要素を focus してからキーを発火するため、フォーカス状態に依存しない。
                await chat_input.press("Enter")
                if await self._composer_cleared(chat_input):
                    log.info("Zoom: chat message sent")
                    return
                last_error = RuntimeError("composer not cleared after Enter")
                log.warning("Zoom: send not confirmed (attempt %d/2)", attempt + 1)
            except PWTimeout as e:
                last_error = e
                log.warning("Zoom: send attempt %d/2 failed: %s", attempt + 1, e)
        # composer を掴めず timeout した場合は、次の実機 run で正しい selector を確定できる
        # よう実 DOM の手掛かりを残す（診断は best-effort で、元エラーは必ず伝播させる）(#601)。
        # composer は掴めたが送信確定しなかった（not cleared）ケースは別事象なので採取しない。
        if isinstance(last_error, PWTimeout):
            await dump_zoom_chat_diagnostics(page, frame)
        raise last_error

    @staticmethod
    async def _ensure_chat_panel_open(frame):
        """チャット入力欄を可視にして Locator を返す（冪等）。

        ``is_visible()`` の単発判定ではなく ``wait_for`` で再クエリして可視を確認する。
        既に開いていればトグルを押さない（押すとパネルを閉じて送信が落ちるため #597）。
        可視にならないときだけチャットボタンを押して開く。
        """
        from playwright.async_api import TimeoutError as PWTimeout

        chat_input = frame.locator(_ZOOM_CHAT_COMPOSER_SELECTOR).first
        try:
            await chat_input.wait_for(state="visible", timeout=2_000)
            return chat_input
        except PWTimeout:
            pass
        chat_btn = frame.locator(
            'button[aria-label="open the chat panel"], button[aria-label*="chat" i], button[aria-label*="チャット"]'
        ).first
        await chat_btn.wait_for(state="visible", timeout=5_000)
        await chat_btn.click()
        await chat_input.wait_for(state="visible", timeout=5_000)
        return chat_input

    @staticmethod
    async def _composer_cleared(chat_input) -> bool:
        """Enter 後に composer が空に戻ったか（= 送信されたか）を確認する。

        textarea / input は ``value``、contenteditable は ``innerText`` を見る。
        最大 ~2 秒ポーリングし、空になれば送信成功とみなす。
        """
        for _ in range(10):
            try:
                content = await chat_input.evaluate("el => (el.value !== undefined ? el.value : el.innerText) || ''")
            except Exception:
                return False
            if not str(content).strip():
                return True
            await asyncio.sleep(0.2)
        return False


class GoogleMeetSession:
    """Google Meet への signed-in ゲスト参加 (MeetingJoiner Strategy) (#630, #1066)。

    匿名ゲスト参加は Google の anti-bot に構造的に弾かれる（ホスト在室・クリーンな状態でも
    「あなたはこのビデオハングアウトに参加できません」で即ブロック。実機確認済み
    ＝ docs/history/20260707_google-meet-bot-join-signin-requirement.md）。そのため
    専用 Google アカウントの **storage_state**（Playwright 標準の cookie + origin storage の
    JSON）を注入して signed-in で参加する。storage_state は会議参加のセッションを提供する connector が持ち、
    本体が参加のたびに受け取って一時ファイルに置き、``GOOGLE_MEET_STORAGE_STATE_PATH`` で場所を伝える
    （host の参加は同じプロセスの環境変数、コンテナは固定パスへの mount。``meeting_session.py``。#3506）。
    未設定・不在なら**匿名 fallback せず** ``AudioSourceUnavailable``（取得導線付き）で terminal に落とす
    （config ゲート #1066）。

    selector は Google の class 名がランダム生成のため aria-label/text に依存した暫定値で、
    初回の実機 signed-in join run で ``save_dom_evidence`` の採取結果から確定させる前提。
    """

    _STORAGE_STATE_ENV = SESSION_PATH_ENV

    def __init__(
        self,
        url: str,
        *,
        display_name: str = _DEFAULT_DISPLAY_NAME,
        consent_message: str = _CONSENT_MESSAGE,
        headless: bool = True,
        avatar_png: Path | None = _DEFAULT_AVATAR,
        storage_state: Path | None = None,
    ) -> None:
        self._url = url
        # display_name は MeetingJoiner インターフェースの対称性のため受け取るが、signed-in
        # では表示名を上書きできない（Google プロフィール名が支配）ため join では使わない (#1066 D5)。
        self._display_name = display_name
        self._consent_message = consent_message
        self._headless = headless
        self._avatar_png = avatar_png
        # storage_state は明示指定 > env（本体が connector から受け取った一時ファイル。meeting_session.py）。
        if storage_state is None:
            env_path = os.environ.get(self._STORAGE_STATE_ENV, "")
            storage_state = Path(env_path) if env_path else None
        self._storage_state = storage_state
        self._page = None  # _join_page() 完了後〜退出までの間だけ有効
        self._chat_lock = asyncio.Lock()

    PLATFORM = "google_meet"
    # signed-in ではログインしたアカウントの名前が出て変えられないので、人名を受け付けない (#1066, #3665)。
    name_part = None

    @staticmethod
    def matches(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return "meet.google.com" in host

    def _require_signed_in(self) -> None:
        """signed-in セッションの前提（storage_state 実在）を検証する config ゲート (#1066)。

        未設定 / ファイル不在なら**匿名 fallback せず** ``AudioSourceUnavailable`` を送出する。
        依存欠落（storage_state 未整備）は本質的に terminal で、session はこれを retry しない。
        """
        path = self._storage_state
        if path is None or not path.is_file():
            raise AudioSourceUnavailable(
                "Google Meet の signed-in join にはログイン済みのセッションが必要です"
                "（会議参加のセッションを受け取れませんでした）。\n"
                f"→ {SETUP_HINT}"
            )

    async def join(
        self,
        stop: asyncio.Event,
        on_joined: Callable[[], None] | None = None,
    ) -> None:
        self._require_signed_in()
        async with _browser_context(
            headless=self._headless, avatar_png=self._avatar_png, storage_state=self._storage_state
        ) as (_, page):
            async with _joined_session(self, page, on_joined=on_joined):
                await stop.wait()

    async def _leave_meeting(self, page) -> None:
        """Google Meet から明示退出する（ツールバー自動非表示に備え force クリック）。"""
        log.info("Google Meet: leaving meeting…")
        leave_btn = page.locator(_GOOGLE_MEET_JOINED_MARKERS["toolbar"]).first
        await leave_btn.click(timeout=3_000, force=True)
        log.info("Google Meet: left meeting")
        runlog = current_runlog()
        assert runlog is not None  # listen は常に with RunLog(...) 内で動く
        runlog.event_sync("bot_left", stage="listen", platform="google_meet")

    async def _join_page(self, page, on_joined: Callable[[], None] | None = None) -> None:
        # click 前区間（signed-in 確認〜goto〜Join click）の bare 例外変換は Teams/Zoom と
        # 共通の run_pre_click に集約している (#2236, #2231)。``_require_signed_in()`` が
        # 投げる ``AudioSourceUnavailable`` は config ゲート由来の terminal（導線付き・retry
        # なし）なので、run_pre_click は他の bare 例外と違いこれを変換せず素通しする
        # （grill 意思決定 #1）。click 後の窓は #894 の担当。
        await run_pre_click(page, provider="google_meet", prejoin_and_click=lambda: self._prejoin_and_click(page))
        await self._post_click(page, on_joined)

    async def _prejoin_and_click(self, page) -> None:
        """signed-in 前提確認 〜 goto 〜 Join click までの click 前区間 (#2236)。

        この区間の失敗はすべて冪等（``_join_page`` の再実行が幽霊 Bot を生まない）。呼び元が
        例外を ``JoinFailed(phase="pre_click")`` へ正規化する（``AudioSourceUnavailable`` は
        例外）。
        """
        # signed-in の前提（storage_state 実在）を最初に確認する。両 join 経路
        # （GoogleMeetSession.join / WebRTCBrowserCapture.stream）はこの _join_page を通る
        # ため、ここが唯一の config ゲートになる。未整備なら匿名を試さず terminal に落とす。
        self._require_signed_in()

        log.info("Google Meet: navigating to %s", self._url)
        # goto 失敗は click 前 ＝ pre_click（冪等）。例外はそのまま送出され retry 対象。
        await page.goto(self._url, wait_until="domcontentloaded", timeout=30_000)

        # signed-in では名前入力欄は出ない（プロフィール名が使われる）。prejoin の ready
        # signal は参加ボタンの出現。出なければ pre_click 失敗（retry 可）で terminal probe する。
        prejoin_started = time.monotonic()
        won = await _race_markers(page, _GOOGLE_MEET_PREJOIN_MARKERS, timeout_ms=_PREJOIN_RACE_CEILING_MS)
        # 勝者・経過時間・決着時点の URL を残す（Teams #2231 と同じ観測点 #2236）。
        emit_prejoin_race(
            "google_meet",
            winner=won,
            elapsed_ms=int((time.monotonic() - prejoin_started) * 1_000),
            url=page_url(page),
        )
        if won is None:
            raise await fail_prejoin(
                page, provider="google_meet", terminal_markers=_GOOGLE_MEET_PREJOIN_TERMINAL_MARKERS
            )
        emit_join_phase("google_meet", "prejoin", int((time.monotonic() - prejoin_started) * 1_000))

        # マイクを OFF にしてから参加する (#581 と同じ方針)。トグルが見つからない・操作に
        # 失敗しても join は続行する（best-effort）。
        try:
            mic_toggle = page.locator('[aria-label="マイクをオフにする"], [aria-label*="Turn off microphone"]').first
            await mic_toggle.click(timeout=2_000)
            log.info("Google Meet: mic muted on prejoin")
        except Exception as e:
            log.debug("Google Meet: could not mute mic on prejoin: %s", e)

        join_btn = page.locator(_GOOGLE_MEET_PREJOIN_MARKERS["join_button"]).first
        await join_btn.click()

    async def _post_click(self, page, on_joined: Callable[[], None] | None) -> None:
        """Join click 後の区間（参加確定〜consent 送信）(#2236)。

        非冪等・try の外に置く理由は ``TeamsSession._post_click`` と同じ（#688 ②, #894）。
        """
        # post-click race: joined/lobby/terminal を同時 race する ground truth ゲート
        # （Teams/Zoom と同じ設計 #689/#664）。signed-in でも block されうるため anti_bot 等の
        # terminal_markers を用意している。
        await confirm_join(
            page,
            provider="google_meet",
            joined_markers=_GOOGLE_MEET_JOINED_MARKERS,
            lobby_markers=_GOOGLE_MEET_LOBBY_MARKERS,
            terminal_markers=_GOOGLE_MEET_TERMINAL_MARKERS,
            on_joined=on_joined,
        )
        log.info("Google Meet: joined (marker confirmed)")
        self._page = page
        # consent はベストエフォート: 送信できなくても join は継続する。
        with contextlib.suppress(Exception):
            await self._send_chat(page, self._consent_message)

    async def post_chat(self, text: str, html: str | None = None) -> None:
        """Meeting Chat へ任意テキストを投稿する。会議参加中のみ有効。

        Google Meet のチャットは textarea（plain text 専用）のため ``html`` は使わない。
        """
        page = self._page
        if page is None:
            log.warning("Google Meet: post_chat skipped (not in meeting)")
            return
        async with self._chat_lock:
            await self._send_chat(page, text)

    async def _send_chat(self, page, text: str) -> None:
        """Meeting Chat へ 1 メッセージ送信する。selector は実機未検証の暫定値 (#630)。"""
        chat_input = await self._ensure_chat_panel_open(page)
        await chat_input.fill(text)
        await chat_input.press("Enter")
        log.info("Google Meet: chat message sent")

    @staticmethod
    async def _ensure_chat_panel_open(page):
        """チャット入力欄を可視にして Locator を返す（冪等）。"""
        from playwright.async_api import TimeoutError as PWTimeout

        chat_input = page.locator(
            'textarea[aria-label="メッセージを送信"], textarea[aria-label*="Send a message"], '
            'textarea[placeholder*="メッセージ"]'
        ).first
        try:
            await chat_input.wait_for(state="visible", timeout=2_000)
            return chat_input
        except PWTimeout:
            pass
        chat_btn = page.locator('button[aria-label*="チャット"], button[aria-label*="Chat with everyone"]').first
        await chat_btn.wait_for(state="visible", timeout=5_000)
        await chat_btn.click()
        await chat_input.wait_for(state="visible", timeout=5_000)
        return chat_input


def meeting_joiner_class(url: str) -> type[TeamsSession] | type[ZoomSession] | type[GoogleMeetSession] | None:
    """URL から MeetingJoiner Strategy のクラスを選ぶ。対応外の URL なら None。

    参加処理を作る ``resolve_meeting_joiner`` と、参加者名を決める ``bot_name`` が同じ判定を使う (#3665)。
    """
    for cls in (TeamsSession, ZoomSession, GoogleMeetSession):
        if cls.matches(url):
            return cls
    return None


def resolve_meeting_joiner(
    url: str, *, headless: bool = True, display_name: str = _DEFAULT_DISPLAY_NAME
) -> TeamsSession | ZoomSession | GoogleMeetSession:
    """URL から MeetingJoiner Strategy を選択する。

    ``display_name`` は参加者一覧に出す名前（#3665。呼び元が ``bot_name`` で決めたもの）。Google Meet は
    ログインしたアカウントの名前が出て変えられないので渡さない（#1066）。
    """
    cls = meeting_joiner_class(url)
    if cls is GoogleMeetSession:
        return GoogleMeetSession(url, headless=headless)
    if cls is not None:
        return cls(url, headless=headless, display_name=display_name)
    raise ValueError(
        f"サポートされていない会議 URL です: {url}\n"
        "対応: teams.microsoft.com / teams.live.com / zoom.us / meet.google.com"
    )


# ---------------------------------------------------------------------------
# AudioCapture Strategy 実装
# ---------------------------------------------------------------------------


class WebRTCBrowserCapture:
    """ブラウザBot参加 + WebRTC JS hook での音声キャプチャ (AudioCapture Strategy)。

    macOS dev 環境向け。WebRTC init_script をブラウザ context と共有する必要があるため、
    MeetingJoiner と AudioCapture を分離できない技術的な例外。
    PulseAudioCapture + MeetingJoiner の分離モデルと使い分ける。
    """

    def __init__(
        self,
        url: str,
        *,
        headless: bool = True,
        avatar_png: Path | None = _DEFAULT_AVATAR,
        display_name: str = _DEFAULT_DISPLAY_NAME,
    ) -> None:
        self._url = url
        self._headless = headless
        self._avatar_png = avatar_png
        self._display_name = display_name  # 参加処理へそのまま渡す（#3665）
        self._joiner: TeamsSession | ZoomSession | GoogleMeetSession | None = None  # stream() 実行中のみ有効

    async def post_chat(self, text: str, html: str | None = None) -> None:
        """Meeting Chat へ任意テキストを投稿する。stream() で参加中のみ有効、それ以外は no-op。"""
        joiner = self._joiner
        if joiner is None:
            log.warning("WebRTCBrowserCapture: post_chat skipped (not streaming)")
            return
        await joiner.post_chat(text, html)

    async def stream(
        self,
        queue: asyncio.Queue[bytes],
        stop: asyncio.Event,
        ready_event: asyncio.Event | None = None,
    ) -> None:
        self.started_at = None
        self.ended_at = None
        self.incomplete = False

        joiner = resolve_meeting_joiner(self._url, display_name=self._display_name)
        # Google Meet の signed-in join は storage_state を context へ注入する必要がある (#1066)。
        # WebRTC hook を積む本経路が全 provider の context を開くため、joiner が持つ
        # storage_state をここで拾って渡す（Teams/Zoom は属性を持たず None ＝ 従来どおり）。
        storage_state = getattr(joiner, "_storage_state", None)

        def _on_started(started_at: float) -> None:
            self.started_at = started_at

        sink = _WebRTCAudioSink(queue, on_started=_on_started)

        def _mark_ready() -> None:
            if ready_event is not None and not ready_event.is_set():
                ready_event.set()

        async with _browser_context(
            headless=self._headless, avatar_png=self._avatar_png, storage_state=storage_state
        ) as (context, page):
            # context.expose_function: 全フレームに登録。PNA/CSP を完全に回避。
            # 穴は 2 つ: 音声（__shepherdAudioChunk）と報告（__shepherdAudioEvent、#2693）。
            await context.expose_function("__shepherdAudioChunk", sink.on_chunk)
            await context.expose_function("__shepherdAudioEvent", sink.on_event)
            await context.add_init_script(_WEBRTC_JS)
            try:
                self._joiner = joiner
                # 参加確定（toolbar/mic 検出）で ready を立てる。最初の音声チャンクでは
                # 立てない (#651)。参加に失敗すれば _join_page が例外を送出し伝播する。
                # join/leave は _joined_session が対で所有し、停止時に必ず明示退出する (#688)。
                async with _joined_session(joiner, page, on_joined=_mark_ready):
                    try:
                        await stop.wait()
                    finally:
                        self.incomplete = not await _flush_webrtc_audio(page)
            finally:
                self._joiner = None
                # 最後の音声が届いた時刻。退出時の flush で送り切った分を含むので、ほぼ退出の時刻（#3237）。
                self.ended_at = sink.last_received_at


# JS フックが __shepherdAudioEvent で報告してよい RunLog 語彙と、その level・payload のキーごとの型
# （#2693 / #3104）。許可した名前とキー以外は書かず、値は型に揃える（決定論と積極的制約）。
# 語彙は core/dogs/shepherd/doctor.md と対。
_WEBRTC_HOOK_WHERE = frozenset({"send", "track", "context"})
# 音声の取り出し方と、ScriptProcessor へ切り替えた理由（#2264）。
_WEBRTC_METHODS = frozenset({"mstp", "script_processor"})
_WEBRTC_SWITCH_REASONS = frozenset({"two_live_tracks", "unsupported", "sample_rate", "reader_error"})


def _clip(n: int) -> Callable[[Any], str]:
    return lambda v: str(v)[:n]


def _enum(allowed: frozenset[str]) -> Callable[[Any], str]:
    """許可した値はそのまま、それ以外は ``unknown`` にする。"""
    return lambda v: v if v in allowed else "unknown"


# 全報告に付く共通キー: どのフック（frame）の・いつ（JS 側の発生時刻）の出来事か。
_WEBRTC_HOOK_COMMON: dict[str, Callable[[Any], object]] = {"hook": _clip(16), "at": _clip(40)}
# 音声トラックの接続・切断。``tracks`` はそのフックで**いま接続中**の本数（接続後 / 切断後）。正常時の状態も残す。
# ``method`` はそのとき音声を取り出している方式（``mstp`` / ``script_processor``、#2264）。
_WEBRTC_TRACK_SCHEMA: dict[str, Callable[[Any], object]] = {
    "tracks": int,
    "track_id": _clip(80),
    "method": _enum(_WEBRTC_METHODS),
}
_WEBRTC_HOOK_EVENTS: dict[str, tuple[str, dict[str, Callable[[Any], object]]]] = {
    name: (level, {**_WEBRTC_HOOK_COMMON, **schema})
    for name, (level, schema) in {
        "audio_chunk_dropped": ("warning", {"dropped": int, "dropped_seconds": float, "first_at": str, "last_at": str}),
        "audio_hook_error": (
            "warning",
            {"where": _enum(_WEBRTC_HOOK_WHERE), "error": _clip(500)},
        ),
        "audio_hook_recovered": ("warning", {"attempts": int, "seconds": float}),
        "audio_track_attached": ("info", _WEBRTC_TRACK_SCHEMA),
        "audio_track_ended": ("info", _WEBRTC_TRACK_SCHEMA),
        "audio_hook_switched": (
            "warning",
            {
                "from": _enum(_WEBRTC_METHODS),
                "to": _enum(_WEBRTC_METHODS),
                "reason": _enum(_WEBRTC_SWITCH_REASONS),
                "error": _clip(500),
                "tracks": int,
            },
        ),
        # 取り出した量と実際の経過時間（間隔ごと・終了時の端数）。正常時の状態も残す（#2264）。
        "audio_capture_rate": (
            "info",
            {"produced_seconds": float, "wall_seconds": float, "method": _enum(_WEBRTC_METHODS), "tracks": int},
        ),
        # 受信・デコード段の量（inbound-rtp の区間差分、受信トラックごと）。
        "audio_rtp_stats": (
            "info",
            {
                "track_id": _clip(80),
                "total_samples_received": int,
                "concealed_samples": int,
                "packets_lost": int,
                "jitter_buffer_delay": float,
                "wall_seconds": float,
            },
        ),
    }.items()
}
_WEBRTC_BYTES_PER_SECOND = 48000 * 4  # Float32 PCM 48 kHz mono
# 退出時の flush（未送信の送り切り）を待つ上限。10 秒分ずつ送るので 300 秒分でも数秒で終わる
# （実測 0.03 秒 / 10 秒分）。超えたら送信口に依存しない __shepherdAudioStatus で状態だけ回収する。
_WEBRTC_FLUSH_TIMEOUT_S = 10.0
_WEBRTC_STATUS_TIMEOUT_S = 2.0


class _WebRTCAudioSink:
    """JS フック（``_WEBRTC_JS``）から CDP 経由で届く音声と報告を受ける口（#2693）。

    ``on_chunk`` は '|' 区切りの base64 チャンク列（1 批量）を受け取る。**全チャンクを復号してから**
    キューへ入れるので、送信が失敗（reject）した批量は何も入っていない。JS はその批量をそのまま
    再送するだけで、重複も途中受理も起きない。
    ``on_event`` は JS の失敗・捨てた量の報告で、``_WEBRTC_HOOK_EVENTS`` の語彙とキーだけを型に揃えて
    RunLog に書く。
    """

    def __init__(self, queue: asyncio.Queue[bytes], *, on_started: Callable[[float], None]) -> None:
        self._queue = queue
        self._on_started = on_started
        self._first = True
        # 最後に音声が届いた時刻（epoch 秒）。録音の終了時刻として manifest に残す（#3237）。
        self.last_received_at: float | None = None

    async def on_chunk(self, b64_combined: str) -> None:
        chunks = [base64.b64decode(b64) for b64 in b64_combined.split("|") if b64]
        if chunks:
            self.last_received_at = time.time()
        if self._first and chunks:
            # 最初のチャンクは liveness ゲートではなく観測マイルストーン (#651)。
            # ready は会議参加確定（_join_page の on_joined）で立てる。
            # 溜まっていた分がまとめて届くことがあるので、開始時刻は批量全体の長さで遡る。
            self._first = False
            self._on_started(time.time() - sum(len(c) for c in chunks) / _WEBRTC_BYTES_PER_SECOND)
            log.info("WebRTCBrowserCapture: first audio chunk received via CDP")
            _record_listen_event("audio_capture_started", level="info", method="webrtc_cdp")
        for audio_bytes in chunks:
            await self._queue.put(audio_bytes)

    async def on_event(self, payload: str) -> None:
        try:
            data = json.loads(payload)
        except ValueError:
            log.warning("WebRTCBrowserCapture: unreadable hook event ignored: %r", payload[:200])
            return
        event = data.get("event") if isinstance(data, dict) else None
        if event not in _WEBRTC_HOOK_EVENTS:
            log.warning("WebRTCBrowserCapture: unknown hook event ignored: %r", event)
            return
        level, schema = _WEBRTC_HOOK_EVENTS[event]
        fields = {}
        for key, coerce in schema.items():
            try:
                fields[key] = coerce(data[key]) if data.get(key) is not None else None
            except (TypeError, ValueError):
                fields[key] = None
        getattr(log, level)("WebRTCBrowserCapture: hook %s %s", event, fields)
        _record_listen_event(event, level=level, source="webrtc", **fields)


def _record_listen_event(event: str, *, level: str, **payload) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(event, stage="listen", level=level, **payload)


async def _flush_webrtc_audio(page) -> bool:
    """退出で frame を破棄する前に、全 frame の未送信音声を送り切る（#2693）。

    flush の戻り値は ``{last_error, unsent_seconds, dropped_seconds}``。送り切れなかった
    （``unsent_seconds``）か捨てた分があれば録音は不完全として ``audio_recording_incomplete`` に
    理由の文面と秒数を残す。flush 自体が返らない（送信が未解決のまま）ときは、送信口に依存しない
    同期の ``__shepherdAudioStatus`` で同じ形の状態を回収して載せる。
    """
    complete = True
    for frame in page.frames:
        exc: BaseException | None = None
        try:
            status = await asyncio.wait_for(
                frame.evaluate("async () => window.__shepherdAudioFlush ? await window.__shepherdAudioFlush() : null"),
                timeout=_WEBRTC_FLUSH_TIMEOUT_S,
            )
        except Exception as caught:
            exc = caught
            status = await _webrtc_audio_status(frame)
        reason = _webrtc_incomplete_reason(status, exc)
        if reason is None:
            continue
        complete = False
        fields = status if isinstance(status, dict) else {}
        error = (
            f"{type(exc).__name__}: {exc}"
            if exc and str(exc)
            else type(exc).__name__
            if exc
            else fields.get("last_error")
        )
        log.error("WebRTC audio %s: %s %s", reason, error, fields)
        _record_listen_event(
            "audio_recording_incomplete",
            level="error",
            source="webrtc",
            reason=reason,
            error=error,
            **({"error_type": type(exc).__name__} if exc else {}),
            **{k: fields.get(k) for k in ("unsent_seconds", "dropped_seconds") if k in fields},
        )
    return complete


def _webrtc_incomplete_reason(status: object, exc: BaseException | None) -> str | None:
    """録音が不完全なら理由、完全なら None。``flush_failed`` は末尾が欠けた（flush が返らない・未送信が残った）、
    ``chunks_dropped`` は送り切れたが会議中に上限超過で捨てた分がある。"""
    if exc is not None:
        return "flush_failed"
    if not isinstance(status, dict):
        return None
    if status.get("unsent_seconds"):
        return "flush_failed"
    if status.get("dropped_seconds"):
        return "chunks_dropped"
    return None


async def _webrtc_audio_status(frame) -> dict:
    """flush が返らなかった frame の状態を、送信口に依存しない同期関数で回収する。"""
    try:
        status = await asyncio.wait_for(
            frame.evaluate("() => window.__shepherdAudioStatus ? window.__shepherdAudioStatus() : null"),
            timeout=_WEBRTC_STATUS_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001 — 診断の回収失敗で退出を止めない
        log.warning("WebRTC audio status unavailable: %s", exc)
        return {}
    if not isinstance(status, dict):
        return {}
    return {key: status.get(key) for key in ("last_error", "unsent_seconds", "dropped_seconds")}
