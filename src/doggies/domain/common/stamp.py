"""成果物フォルダ・ファイル名に押す時刻刻印（``YYYYMMDD_HHMM``）。

犬をまたいで同じ書式を使うため、``strftime`` の書式をここ 1 箇所に閉じる（#1876）。
shepherd は議事録のファイル名と Slack スレッド表題（``domain/shepherd/types.session_stamp``）、
husky は作業フォルダ名の prefix（``commands/husky/chat``）で使う。

刻印は「分」までで止める。秒は同日内の並び順（本刻印の目的）に寄与せず、
フォルダ名を長くするだけのため。
"""

from __future__ import annotations

from datetime import datetime


def folder_stamp(moment: datetime) -> str:
    """``moment`` を ``YYYYMMDD_HHMM`` へ整形する。"""
    return moment.strftime("%Y%m%d_%H%M")
