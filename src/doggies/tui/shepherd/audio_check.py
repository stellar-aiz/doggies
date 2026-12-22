"""録音開始前に機器側と収音側の測定結果を別々に表示する。"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import click
from rich.console import Console
from rich.table import Table
from rich.text import Text

from doggies.domain.shepherd.events import audio_source_label


def _level(peak: float | None) -> str:
    return "未測定" if peak is None else f"{peak:.3g}"


def show_audio_check(result: dict) -> None:
    console = Console()
    devices = Table("音源", "機器", "既定", "機器ピーク", "取得先")
    for device in result["devices"]:
        source = device["source"]
        devices.add_row(
            audio_source_label(source),
            Text(device["name"]),
            "既定" if device["default"] else "",
            _level(device["peak"]),
            "取得先" if device["id"] == result["inputs"][source]["id"] else "",
        )
    console.print(devices)
    console.print("既定の再生先と、自動追従で録る機器は異なることがあります。機器ピークだけでは収音を確認できません。")
    inputs = Table("音源", "取得先", "実収音", "実収音ピーク")
    labels = {"waiting": "未測定", "failed": "取得失敗", "silent": "無音", "active": "入力あり"}
    for source, reading in result["inputs"].items():
        inputs.add_row(
            audio_source_label(source),
            Text(reading["name"] or "未確認"),
            labels[reading["state"]],
            _level(reading["peak"]),
        )
    console.print(inputs)
    for source, message in result["errors"].items():
        label = "テスト音" if source == "tone" else audio_source_label(source)
        console.print(Text(f"{label}　{message}", style="yellow"))


def confirm_audio(inspect_audio: Callable[..., Coroutine[Any, Any, dict]]) -> bool:
    """明示的な開始までは録音セッションを作らない。"""
    action = "r"
    while True:
        test = action in ("m", "t")
        if test:
            click.echo("確認用の音声は保存しません。マイクに向かって話してください。")
        show_audio_check(asyncio.run(inspect_audio(test=test, tone=action == "t")))
        action = click.prompt(
            "r 一覧更新 / m 発声確認 / t 既定先でテスト音を再生 / s 録音開始 / q 中止",
            type=click.Choice(["r", "m", "t", "s", "q"]),
            default="q",
            show_choices=False,
        )
        if action in ("s", "q"):
            return action == "s"
