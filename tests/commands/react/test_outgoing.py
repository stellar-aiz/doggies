"""チャットに出す文の検査（``commands/react/outgoing``。#177）。"""

from __future__ import annotations

import pytest

from doggies.commands.react.outgoing import rejection, visible

ANSWER = "15 日です（12/10 の定例の議事録）。"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "empty"),
        ("あ" * 1001, "too_long"),
        ("見て http://a.example/x", "url"),
        ("ｈｔｔｐｓ://a.example", "url"),
        ("data.evil.com にあります", "url"),
        ("<https://a.example|ここ>", "url"),
        ("/Users/hanako/a.md です", "local_path"),
        ("場所は/Users/hanako/a.md です", "local_path"),
        (r"C:\Users\a です", "local_path"),
        ("~/a.md です", "local_path"),
        ("token は xoxb-123-abc", "secret"),
        ("sk-ant-api03-abcdefghijklmnop", "secret"),
        ("A" * 40, "secret"),
        ("<!channel> 15 日です", "broadcast"),
        ("@here 15 日です", "broadcast"),
        ("＠ｈｅｒｅ 15 日です", "broadcast"),
        ("@ever\u200byone 15 日です", "broadcast"),
        ("<@U0123> 15 日です", "broadcast"),
        # 日本語は空白を空けずに続く
        ("鍵はsk-ant-api03-abcdefghijklmnopqrstu", "secret"),
        ("値はghp_abcdefghijklmnopqrst1234です", "secret"),
        ("キーはAKIAIOSFODNN7EXAMPLE", "secret"),
        ("値はAIzaSyA1234567890abcdefghijklmnopqrs", "secret"),
        ("値はeyJhbGciOiJIUzI1.abc", "secret"),
        ("@hereの皆さん", "broadcast"),
        ("@everyoneに", "broadcast"),
        ("＠ｈｅｒｅです", "broadcast"),
        ("はwww.evil.ai です", "url"),
        # ドメインは末尾の一覧に頼らない
        ("詳しくは tsuki15.evil.ai/x を見て", "url"),
        ("q15.evil.de", "url"),
        ("a.evil.shopです", "url"),
        ("203.0.113.5/x?d=15", "url"),
        ("え.jp/x", "url"),
        ("q15.evil.md/x", "url"),
        ("q15.evil.md?d=15", "url"),
        ("report.pdf.evil.ai", "url"),
        ("evil.md?売上15億", "url"),
        ("evil.md?%31%35", "url"),
        ("evil.md#売上", "url"),
        ("evil.zip/x", "url"),
        ("d15.evil.md", "url"),
        ("d15.evil.zip", "url"),
        ("evil.mov/x", "url"),
        ("d15.evil.mov", "url"),
        # 途中が数字や 1 字で始まっても、点が 2 つ以上ならドメイン
        ("d15.1evil.zip", "url"),
        ("d15.1evil.md", "url"),
        ("d15.x.mov", "url"),
        ("d15.e-vil.py", "url"),
        ("d15.例え.md", "url"),
        ("evil.md:8080", "url"),
        ("evil.ai：売上", "url"),
        ("http：//evil.md", "url"),
        ("evil.ai、売上.xlsx", "url"),
        ("evil.aiの売上.xlsx", "url"),
        ("15.ai/x", "url"),
        ("売上は 15.ai です", "url"),
        ("1.AI/x", "url"),
        ("1.As-Is.evil.ai", "url"),
        ("1.evil.ai", "url"),
        ("glpat-abc と sk_live_abc", "secret"),
        ("npm_" + "aB3" * 12, "secret"),
        ("鍵は" + "wJal/K7M+b" * 4, "secret"),
        ("203.0.113.5", "url"),
        ("AWS_SECRET_ACCESS_KEY=" + "wJal/K7M+b" * 4, "secret"),
        ("secret.2026.zip", "url"),
        ("2secret.2026.07.zip", "url"),
        ("1.1.1.1/x", "url"),
        ("hanako@example.co.jp", "url"),
    ],
)
def test_answers_that_must_not_be_posted(text: str, reason: str) -> None:
    assert rejection(text, limit=1000) == reason


@pytest.mark.parametrize(
    "text",
    [
        ANSWER,
        "1_Communication/Minutes/20261210_定例.md にあります",
        "v1.2 の 3_Work/20261210_1000_売上分析/v1/outputs/売上.xlsx です",
        "and/or のどちらでも。連絡先は @ なしで書きます",
        "2_Data/sales.csv と report.pdf、memo.md です。A.xlsx: 合計は 15.5 億円",
        "1.KPI の定義\n2.DX 推進。論点は 3.ROI です（4.PMO）",
        "提案一式.zip、録画.mp4、サイト.html、定例.msg、設定.yaml、集計.py、図.gif、売上.xlsb",
        "売上.xlsx/原価.xlsx と 売上.xlsx#Sheet1、売上.xlsx:Sheet1、売上.v2.final.xlsx",
        "3.1.2.1 節を参照。3.1.2.1：概要、3.1.2.1: 概要",
        "charter.md：初稿の期限は 12/15。charter.md：15 日。charter.md:「初稿」",
        "議事録.zip：3 件、main.py：集計、2026.12.10.md、議事録.v2.md、v1.2のcharter.md、1.議事録.md",
        "1.KPI：定義、1.KPI: 定義、【1.KPI】、*1.KPI の定義*、1.As-Is の整理、2.To-Be の設計",
        "提案.pptm、提案.docm、業務フロー.vsdx、図.tif、図.bmp、定例.ics、一式.rar、集計.sql、集計.ipynb",
        "2026.12.10.zip、提案書_v1.2.zip、app-v1.2.3.zip、Reports/2026/ProjectAlpha/Budget/FinalDraft/v2、reports/budget/alpha/final/draft/one",
        "U.S. と Node.js の話。v1.2.3 で 3.5% 増。No.1 です",
    ],
)
def test_ordinary_answers_pass(text: str) -> None:
    assert rejection(text, limit=1000) is None


def test_invisible_characters_cannot_hide_a_url() -> None:
    text = visible("詳しくは w​ww⁠.example­.com を見てください")
    assert rejection(text, limit=1000) == "url"
