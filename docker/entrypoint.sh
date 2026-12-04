#!/usr/bin/env bash
# doggies-shepherd container entrypoint (#556)
#
# やること:
#   1. PulseAudio を起動し null-sink "doggies" を作成
#   2. PULSE_SINK / PULSE_SOURCE を設定（Chromium の再生音 → null-sink → monitor）
#   3. doggies shepherd join "$@" を exec
#
# 注意: stdout は stdio bridge の PCM 専用チャンネル（DOGGIES_STT_BRIDGE=stdio 時）。
# このスクリプトの出力はすべて stderr に流し、PCM ストリームを汚染しない。

set -euo pipefail

{
    mkdir -p "$XDG_RUNTIME_DIR"

    pulseaudio --start --exit-idle-time=-1 --disallow-exit --log-target=stderr

    pactl load-module module-null-sink \
        sink_name=doggies \
        sink_properties=device.description="Doggies"

    echo "[entrypoint] PulseAudio ready: sink=doggies"
} 1>&2

# Chromium (pulse client) の再生先を null-sink に固定し、
# ALSA "pulse" ブリッジ (libportaudio2 は ALSA backend のみ) の読み元を monitor に向ける
export PULSE_SINK=doggies
export PULSE_SOURCE=doggies.monitor

exec doggies shepherd join "$@"
