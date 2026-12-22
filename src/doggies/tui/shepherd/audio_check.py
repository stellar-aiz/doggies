"""録音開始前に機器側と収音側の測定結果を別々に表示する。"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import click
from rich.console import Console
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static

from doggies.domain.shepherd.events import audio_source_label


def _level(peak: float | None) -> str:
    return "未測定" if peak is None else f"{peak:.3g}"


def _choices(result: dict, selected: dict[str, str]) -> list[tuple[str, str | None, str]]:
    """確認と録音中で同じ候補順。切断後も自動に戻せる。"""
    choices = []
    for source in ("onsite", "remote"):
        label = audio_source_label(source)
        current = selected.get(source)
        choices.append((source, None, f"{label}　自動" + ("（選択中）" if current is None else "")))
        for item in result["devices"]:
            if item["source"] == source:
                name = item["name"] + ("（既定）" if item["default"] else "")
                if current == item["id"]:
                    name += "（固定中）"
                choices.append((source, item["id"], f"{label}　{name}　機器ピーク {_level(item['peak'])}"))
    return choices


class AudioPicker(ModalScreen[tuple[str, str | None] | None]):
    """選んだ音源だけ変更する。会議中の確認音は鳴らさない。"""

    BINDINGS = [("escape", "dismiss", "戻る")]

    def __init__(self, result: dict, selected: dict[str, str]):
        super().__init__()
        self.choices = _choices(result, selected)
        self.errors = result["errors"]

    def compose(self) -> ComposeResult:
        yield Static("変更する音源を選択　↑↓ 移動　Enter 決定　Esc 戻る")
        for source, message in self.errors.items():
            yield Static(Text(f"{audio_source_label(source)}　{message}", style="yellow"))
        yield OptionList(*(Text(label) for _, _, label in self.choices))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        source, device_id, _ = self.choices[event.option_index]
        self.dismiss((source, device_id))


def show_audio_check(result: dict, selected: dict[str, str]) -> None:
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
    inputs = Table("音源", "指定", "取得先", "実収音", "実収音ピーク")
    labels = {"waiting": "未測定", "failed": "取得失敗", "silent": "無音", "active": "入力あり"}
    for source, reading in result["inputs"].items():
        selection = "自動"
        if source in selected:
            selection = "固定 " + next(
                (d["name"] for d in result["devices"] if d["source"] == source and d["id"] == selected[source]),
                "（候補にありません）",
            )
        inputs.add_row(
            audio_source_label(source),
            Text(selection),
            Text(reading["name"] or "未確認"),
            labels[reading["state"]],
            _level(reading["peak"]),
        )
    console.print(inputs)
    for source, message in result["errors"].items():
        label = "テスト音" if source == "tone" else audio_source_label(source)
        console.print(Text(f"{label}　{message}", style="yellow"))


def confirm_audio(inspect_audio: Callable[..., Coroutine[Any, Any, dict]], devices: dict[str, str]) -> bool:
    """明示的な開始までは録音セッションを作らない。"""
    action = "r"
    while True:
        test = action in ("m", "t")
        if test:
            click.echo("確認用の音声は保存しません。マイクに向かって話してください。")
        result = asyncio.run(inspect_audio(test=test, tone=action == "t", devices=devices.copy()))
        show_audio_check(result, devices)
        action = click.prompt(
            "r 一覧更新 / d 音源選択 / m 発声確認 / t 既定先でテスト音を再生 / s 録音開始 / q 中止",
            type=click.Choice(["r", "d", "m", "t", "s", "q"]),
            default="q",
            show_choices=False,
        )
        if action in ("s", "q"):
            return action == "s"
        if action == "d":
            options = _choices(result, devices)
            for index, (_, _, label) in enumerate(options, 1):
                click.echo(f"{index}　{label}")
            number = click.prompt("変更する番号（0 で戻る）", type=click.IntRange(0, len(options)), default=0)
            if number:
                source, device_id, _ = options[number - 1]
                if device_id is None:
                    devices.pop(source, None)
                else:
                    devices[source] = device_id
