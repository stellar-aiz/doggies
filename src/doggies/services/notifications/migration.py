"""本体から外した通知の旧設定が残っているのに、それを引き継ぐ connector が入っていないときの案内（#2495）。

**core に Slack の名前が残るのはここ（と互換のための防御）だけ**で、ここは設定の解決にも送信にも使わない。
旧キーが設定にあり、そのキーを ``legacy`` に宣言した connector が導入されていなければ、導入のコマンドを返す。
connector を入れれば、旧キーは connector の宣言（``legacy``）から読まれる。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from doggies.services.connector_settings import read_layers


@dataclass(frozen=True)
class RemovedProvider:
    name: str
    keys: tuple[tuple[str, ...], ...]
    install: str


#: 本体から外した通知先。旧キーは settings.json の中の位置。
REMOVED_PROVIDERS: tuple[RemovedProvider, ...] = (
    RemovedProvider(
        name="slack",
        keys=(("env", "SLACK_BOT_USER_OAUTH_TOKEN"), ("project", "slack", "channel", "id")),
        install="doggies connector add github.com/stellar-aiz/doggies-slack-connector@v0.1.1",
    ),
)


@dataclass(frozen=True)
class MissingConnector:
    provider: str
    keys: tuple[str, ...]
    install: str

    @property
    def message(self) -> str:
        return (
            f"{self.provider} の旧設定（{', '.join(self.keys)}）がありますが、引き継ぐ connector が入っていないので"
            f"送りません。`{self.install}` で導入してください"
            f"（足りない設定は `doggies connector setup {self.provider}`）"
        )


def missing_connectors(project: Path, covered: set[tuple[str, ...]]) -> list[MissingConnector]:
    """旧キーが設定にあり、どの導入済み connector も ``legacy`` に宣言していない通知先。"""
    present: set[tuple[str, ...]] = set()
    for _, settings in read_layers(project)[0]:  # 壊れた層は飛ばす
        present |= {
            key
            for provider in REMOVED_PROVIDERS
            for key in provider.keys
            if settings.extra_value(key) not in (None, "")
        }
    return [
        MissingConnector(provider.name, tuple(".".join(k) for k in found), provider.install)
        for provider in REMOVED_PROVIDERS
        if (found := [k for k in provider.keys if k in present and k not in covered])
    ]
