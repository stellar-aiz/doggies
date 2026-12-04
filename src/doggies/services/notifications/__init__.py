"""host 側の通知配信。資格情報・サービス固有の通信は connector に閉じる。"""

from doggies.services.notifications.protocol import Block, Card, EgressChannel, Ref

__all__ = ["Block", "Card", "EgressChannel", "Ref"]
