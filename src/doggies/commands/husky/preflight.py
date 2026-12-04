"""husky chat の起動前チェック（#1528）。**ターンは止めない**。

PPTX を作る・直す経路は内蔵 skill ``consulting-slides`` だけである（#2946）。その画像化（rhodopsin）が使えるかの
判定はスキル自身の停止（``rhodopsin_unavailable``）が持ち、ここは会話の開始時に予告するだけ（#2900）。
描画プローブはキャッシュされるので、会話ごとの待ちにはならない。

ほかに plugin（v2）の skill の配送・bind・認証を予告する。
"""

from __future__ import annotations

import sys
from rich.console import Console
from dataclasses import asdict, dataclass
from pathlib import Path

from doggies.services import bind_consent, plugin_skills
from doggies.services.llm.auth import (
    LONG_LIVED_TOKEN_KEY,
    LONG_LIVED_TOKEN_SKILL,
    LONG_LIVED_TOKEN_TITLE,
    long_lived_token_warning,
)
from doggies.services.llm.factory import INJECTED_SKILL_ROOTS, supports_injected_skill_roots
from doggies.services.husky_office import (
    PROBE_LAUNCH_FAILED,
    PROBE_MISSING,
    PROBE_OK,
    RHODOPSIN,
    rhodopsin_setup_hint,
)
from doggies.services.husky_rhodopsin import probe_rhodopsin_render

#: plugin の skill を注入する犬（置き場 ``~/.doggies/injections/husky/``。#2502）。
INJECTION_DOG = "husky"

#: rhodopsin の preflight キー（doctor の ``reason`` と同じ綴りを impact に残す。#2900 AC-6）。
RHODOPSIN_UNAVAILABLE = "rhodopsin_unavailable"
#: 内蔵 skill Consulting Slides の名前（#2890）。rhodopsin の唯一の消費者でもある。
CONSULTING_SKILL_NAME = "consulting-slides"


@dataclass(frozen=True)
class PreflightWarning:
    """走らせても止まらないが、成果物が静かに劣化する予告。

    ``key`` は原因を指す機械ラベル。``impact`` は「何がどう欠けるか」、``remedy`` は
    「どうすれば直るか」。``title`` は何の予告かを 1 行で言う見出しで、desktop は会話欄にこれだけを
    出し、押されたら ``impact`` と ``remedy`` を開く（#3097）。全角 20 字を目安に、値を埋め込まない。
    犬スコープ分離により犬ごとに別実装
    （共有すべき規則が 3 犬以上に出てから ``domain/common/`` へ上げる）。
    """

    key: str
    skill: str
    impact: str
    remedy: str
    title: str

    def __post_init__(self) -> None:
        if not self.title.strip() or "\n" in self.title:
            raise ValueError(f"preflight warning {self.key!r} needs a one-line title")

    def payload(self) -> dict:
        return asdict(self)


def _rhodopsin_warnings() -> list[PreflightWarning]:
    """同梱 ``rhodopsin``（PPTX → PNG の描画）が檻の中で使えるか（#2900）。

    描画プローブの結果は host の一時領域に実体の stat を鍵にキャッシュされ（``probe_rhodopsin_render``）、
    実際に描くのは入れ直したときだけなので、会話を開くたびの待ちにはならない。

    ``missing`` の理由（not_built / not_executable / unsupported_platform）はプローブの detail に乗る。
    描けない（``convert_failed``）は別の警告にする: 実体は在るのに檻の中で描けない＝grant か
    フォントの問題で、remedy が違う。起動できない（``launch_failed``）も別の警告にする: 描く前に止まって
    いるのでフォントでも grant でもない。Windows のアプリ制御による拒否などの原因は detail が名指す（#3072）。
    """
    render = probe_rhodopsin_render()
    if render["state"] == PROBE_MISSING:
        return [
            PreflightWarning(
                key=RHODOPSIN_UNAVAILABLE,
                title="スライドの画像化が用意できていません",
                skill=CONSULTING_SKILL_NAME,
                impact="doggies 同梱の rhodopsin（PPTX → PNG の描画）が檻の中に用意できなかったため、"
                f"Consulting Slides の全ページ画像化が止まります（理由: {render.get('detail') or '-'}）。",
                remedy=rhodopsin_setup_hint(),
            )
        ]
    if render["state"] == PROBE_LAUNCH_FAILED:
        return [
            PreflightWarning(
                key=f"{RHODOPSIN}_{render['state']}",
                title="スライドの画像化を起動できません",
                skill=CONSULTING_SKILL_NAME,
                impact=f"rhodopsin は在りますが、{render.get('detail') or '-'}。"
                "Consulting Slides の画像化はここで止まります。",
                remedy="→ `doggies doctor env` の rhodopsin の項（render）を添えて Issue で報告を（#3072）。",
            )
        ]
    if render["state"] != PROBE_OK:
        return [
            PreflightWarning(
                key=f"{RHODOPSIN}_{render['state']}",
                title="スライドを画像にできません",
                skill=CONSULTING_SKILL_NAME,
                impact="rhodopsin は在りますが、檻の中で同梱フォントだけの描画が通りません"
                f"（実測: {render.get('detail') or '-'}）。Consulting Slides の画像化はここで止まります。",
                remedy="→ `doggies doctor env` の rhodopsin の項（render）を添えて Issue で報告を。"
                "システムフォントの grant を足して直さないでください（#2900 の線引き）。",
            )
        ]
    return []


def deck_preflight(*, backend_name: str = "claude") -> list[PreflightWarning]:
    """資料化（consulting-slides）の画像化に使う同梱 ``rhodopsin`` の欠落を、Claude の会話の開始時に予告する。

    #2946 で公式 PPTX スキルの経路を撤去し、その前提だった公式 skill・deck-tools（pptxgenjs・アイコン描画）・
    markitdown の予告は消えた。予告を Claude backend に限るのは #2900 からの挙動で、Codex でもスキル自身の停止
    （``rhodopsin_unavailable``）は効く。
    """
    if backend_name != "claude":
        return []
    return _rhodopsin_warnings()


def plugin_skills_preflight(report: dict | None, *, backend_name: str = "claude") -> list[PreflightWarning]:
    """入っている plugin（v2）の skill が husky に届くかを予告する（#2373）。**ターンは止めない**。

    同じ置き場（``plugin_skills.skill_dir``）
    を見る。host の配送の報告（``services/plugin_skills``）のうち、写せなかった plugin・写さなかった葉・写したのに
    置き場に見えない名前を警告にする。置き場を読ませる口（能力 ``injected_skill_roots``）を持たない backend には
    plugin の skill を渡さないので、入っている plugin があればその旨を 1 本だけ返す。
    """
    if not report:
        return []
    warnings: list[PreflightWarning] = []
    plugins = [p for p in report.get("plugins") or [] if isinstance(p, dict)]
    if not supports_injected_skill_roots(backend_name):
        withheld = sorted(str(p.get("name")) for p in plugins)
        if withheld:
            warnings.append(
                PreflightWarning(
                    key="plugin_skills_backend_lacks_capability",
                    title="plugin のおすすめ操作が使えません",
                    skill=", ".join(withheld),
                    impact=f"{backend_name} backend は注入物の置き場を読ませる口（{INJECTED_SKILL_ROOTS}）を持たず、"
                    f"plugin（{', '.join(withheld)}）の skill を渡せないため、plugin のおすすめ操作は使えません。",
                    remedy="plugin のおすすめ操作は、この口を持つ backend（`--backend claude` など）"
                    "で実行してください。",
                )
            )
        return warnings
    if report.get("outcome") == "failed":
        # 受け渡しの欠け（``handoff_missing`` / ``handoff_invalid``）は host と子の食い違いで、入っている plugin の
        # 有無も分からない。RunLog（``plugin_skills_delivered``）にだけ残し、利用者には出さない。
        if report.get("reason") != "delivery_error":
            return warnings
        warnings.append(
            PreflightWarning(
                key="plugin_skills_delivery_failed",
                title="plugin を読み込めませんでした",
                skill="plugin",
                impact=f"plugin の skill を配送できなかったため（{report.get('reason')}: "
                f"{report.get('exception') or '-'}）、plugin のおすすめ操作は使えません。",
                remedy="`doggies doctor env` の plugins 節で plugin の状態を確かめ、直らなければ Issue で報告を。",
            )
        )
        return warnings
    for plugin in plugins:
        name = str(plugin.get("name"))
        if plugin.get("outcome") == "failed":
            warnings.append(
                PreflightWarning(
                    key="plugin_skills_sync_failed",
                    title="読み込めなかった plugin があります",
                    skill=name,
                    impact=f"plugin {name} の skill を {plugin_skills.managed_plugins_dir(INJECTION_DOG)} へ"
                    f"写せなかったため（{plugin.get('exception')}）、この plugin のおすすめ操作は使えません。",
                    remedy="置き場の権限と空き容量を確かめてください。直らなければ Issue で報告を。",
                )
            )
        for refused in plugin.get("refused") or []:
            warnings.append(
                PreflightWarning(
                    key="plugin_skill_refused",
                    title="読み込まなかった plugin の操作があります",
                    skill=f"{name}:{refused.get('leaf')}",
                    impact=f"{name}:{refused.get('leaf')} は写していません（{refused.get('reason')}）。"
                    "この skill を起動するおすすめ操作は使えません。",
                    remedy="plugin の作者に知らせてください（skill の中に symlink を置けない・名前の規則など）。",
                )
            )
    _added, missing = plugin_skills.candidate_names(report)
    for name in missing:
        warnings.append(
            PreflightWarning(
                key="plugin_skill_missing",
                title="見つからない plugin の操作があります",
                skill=name,
                impact=f"{name} を写したはずなのに {plugin_skills.managed_plugins_dir(INJECTION_DOG)} に見えないため、"
                "この skill を候補に足していません。",
                remedy="このセッションの中では解消できません。繰り返し出る場合は Issue で報告を。",
            )
        )
    return warnings


def bind_preflight(
    resolution: bind_consent.Resolution, project_dir: Path, *, backend_name: str = "claude"
) -> list[PreflightWarning]:
    """利用者が承認していない / 拒否した bind と、backend が bind に書けない見込みの予告（#2442）。

    承認は turn の外（``doggies project bind approve`` / desktop のダイアログ）なので、ここは根拠を渡すだけで
    turn は止めない。
    """
    warnings: list[PreflightWarning] = []
    if resolution.pending:
        listed = "、".join(resolution.pending)
        warnings.append(
            PreflightWarning(
                key="bind_pending",
                title="承認待ちのフォルダがあります",
                skill="",
                impact=f"承認されていない bind があり、この turn では開いていません（{listed}）。",
                remedy=f" 承認するには `doggies project bind approve {project_dir} <path>`（desktop ではダイアログ）。",
            )
        )
    for item in resolution.refused:
        path, reason = item.get("path", ""), item.get("reason", "")
        if reason in (bind_consent.REASON_HANDOFF_MISSING, bind_consent.REASON_HANDOFF_INVALID):
            impact = "host の bind の判定が子に届かなかったので、この turn は bind を開いていません。"
        else:
            impact = f"bind {path} は縛りを通らず開いていません（{reason}）。"
        warnings.append(
            PreflightWarning(
                key="bind_refused", skill="", title="開けなかったフォルダがあります", impact=impact, remedy=""
            )
        )
    if resolution.opened and backend_name == "codex":
        warnings.append(
            PreflightWarning(
                key="bind_write_unsupported_backend",
                title="開いたフォルダに書き込めません",
                skill="",
                impact=(
                    "codex backend は作業フォルダの外へ書けない設定で動くため、"
                    "開いた bind は読めても書けない見込みです。"
                ),
                remedy=" 書き込みが要る作業は claude backend で。",
            )
        )
    return warnings


def auth_preflight(*, backend_name: str = "claude") -> list[PreflightWarning]:
    """Claude の長命トークン未設定を、ターンを消費する**前**に予告する（#1976）。

    未設定なら子は端末の回転する OAuth 資格情報のスナップショットで走り、長いターンの
    途中で失効すると turn ごと落ちる。判定と文言は ``services/llm/auth`` が正本で、
    ここは犬の ``PreflightWarning`` へ詰め替えるだけ。**ターンは止めない**。
    """
    warning = long_lived_token_warning(backend_name=backend_name)
    if warning is None:
        return []
    impact, remedy = warning
    return [
        PreflightWarning(
            key=LONG_LIVED_TOKEN_KEY,
            skill=LONG_LIVED_TOKEN_SKILL,
            title=LONG_LIVED_TOKEN_TITLE,
            impact=impact,
            remedy=remedy,
        )
    ]


def validate_entry(dir: str, prompt: str | None) -> Path:
    """ターンを送る前の入口検査（DIR の実在・空 prompt）。chat と対話 TUI の host が共有する。

    ``prompt=None`` は「最初の依頼をまだ持たない」（対話 TUI。#2193）なので検査しない。
    """
    dir_path = Path(dir).resolve()
    if not dir_path.is_dir():
        Console().print(f"[red]directory not found: {dir}[/]")
        sys.exit(1)
    if prompt is not None and not prompt.strip():
        Console().print("[red]prompt が空です[/]")
        sys.exit(1)
    return dir_path
