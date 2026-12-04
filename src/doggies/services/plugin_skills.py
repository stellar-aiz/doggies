"""v2 の plugin の skill を husky へ配送する（#2373、設計の正本は #2310 v2-2）。

v2 の plugin は既存の犬（当面 husky）のおすすめ操作を足す。plugin の skill（宣言の family ごとの
``<plugin>/<family の skills>/<leaf>/SKILL.md``。#3274）は husky の turn の前に、husky の檻へ注入する置き場
``~/.doggies/injections/husky/<plugin>/skills/<leaf>/``（``DELIVERY_DOG``。#2502）へ全 family を平らに写し、
backend の Provider Adapter が自分の口で読ませる（Claude は ``--plugin-dir``、Codex は ``skills/extraRoots/set``。
#2768）。LLM には ``<plugin>:<leaf>`` の名前で見える。
husky の置き場は husky chat が ``tool_roots`` で申告し、
3 OS の confinement がその分だけを読み取り root に入れる（他の犬の檻には開かない。#2502）。

配送は 2 つの側に分かれる（confined の子は plugin の本体 ``~/.doggies/plugins`` を読めず、置き場へ書けない）:

- **host**（``deliver``）: discover → manifest → dependency（import しない。``plugin_loader.assess``）を通った
  plugin の葉を写し（``assets.sync_skill_leaves``。symlink・規則に合わない名前・利用者の置いた同名の葉は写さない）、
  入っていない plugin の写しを取り下げる（``assets.withdraw_skill_leaves``。doggies が写した物だけ）。結果を
  名前だけの報告（``DeliveryReport``）にして、confined の子の argv（``husky chat --plugin-delivery``）で渡す。
- **子**（``candidate_names``）: 報告のうち写せた名前を、置き場に実在するものに絞って husky の skill の候補
  （``StageSpec.skill_names`` → ``ClaudeAgentOptions.skills``）に足す。報告は RunLog の
  ``plugin_skills_delivered`` に残る（``commands/husky/chat``）。

``doggies plugin remove --purge`` の片付け（``purge``）もここに置く。写しの置き場を知っているのはこの module で、
配送先を足すときは ``purge`` の片付けにも足す（#2381）。

配送は provider を知らない。置き場を読ませる口を持つかは backend の能力（``factory.supports_injected_skill_roots``）で
決まり、持たない backend には子の側が渡さなかった理由を残す（#2768）。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from doggies import paths

log = logging.getLogger(__name__)

#: RunLog の event 名（``commands/husky/chat`` が書く）。doctor の台帳（``core/doctor/common.md``）と揃える。
DELIVERY_EVENT = "plugin_skills_delivered"

#: 報告の形の版。子が読めない形なら ``handoff_invalid`` として記録し、plugin の skill を足さない。
REPORT_VERSION = 1

#: 写しを注入する犬（v2 の plugin は当面 husky のおすすめ操作だけを足す。#2310 v2-2）。
DELIVERY_DOG = "husky"

DeliveryReport = dict[str, Any]

#: 置き場の lock（``assets.sync_skill_leaves`` が作る）。purge では消すが、残っていた物の記録には数えない。
_SYNC_LOCK = ".doggies-sync.lock"


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# ---------------------------------------------------------------------------
# 置き場（``~/.doggies/injections/{dog}``）。provider を知らない中立の関数。Claude の ``--plugin-dir`` も
# Codex の ``skills/extraRoots/set`` も、husky の tool_roots の申告も、この関数の値を通る（#2768）。
# ---------------------------------------------------------------------------


def managed_plugins_dir(dog: str, *, home: Path | None = None) -> Path:
    """犬 ``dog`` の plugin 置き場（``~/.doggies/injections/{dog}``）。**解決済み**の絶対パスを返す。

    backend が ``--plugin-dir`` へ渡す値・setup と配送の投入先・preflight の存在確認が**すべてこの 1 関数**を
    通る（confinement の grant も、husky chat がこの関数の値を ``tool_roots`` で申告する。#2502）。別々に式を
    持つと #1518 型の「grant だけが別の dir を指して skill 0 件」を再生産する。

    ``home`` は canary / テストが fixture の ``$HOME`` で検証するための seam（``confinement.user_skills_dir``
    と同じ役割）。本番経路は渡さない。resolve するのは、profile の allow / bind が**カーネルが照合する
    綴り**でなければ効かないため（macOS の ``/tmp`` → ``/private/tmp`` の罠。#1455 / #1518）。
    """
    return paths.injections_dir(dog, home)


def plugin_dirs(dog: str, *, home: Path | None = None) -> tuple[Path, ...]:
    """犬 ``dog`` の置き場にある ``<plugin>`` dir（``skills/`` を持つ直下 dir のみ、名前順）。

    Adapter が自分の口で読ませる置き場。置き場が無ければ空。存在しないパスを渡すと読み込みに失敗するので、
    実在するものだけ。

    **読めない場合も空に倒す**（``PermissionError`` 等）。``Path.is_dir()`` は ENOENT は握るが EPERM は
    伝播させるので、置き場が sandbox の read root に入っていない子でここが例外になると、plugin と
    無関係な犬のターンごと落ちる。実例: 長時間走る親（``shepherd join``）が旧コードで profile を組み、
    会議中に editable install の実体が更新され、会議後に spawn された子だけが新コードで置き場を
    読みに行って EPERM（2026-08-18）。plugin が届かないことは preflight が別途伝えるので、
    ここは「無い」として先へ進む。
    """
    root = managed_plugins_dir(dog, home=home)
    try:
        if not root.is_dir():
            return ()
        return tuple(sorted(d for d in root.iterdir() if (d / "skills").is_dir()))
    except OSError as exc:
        log.warning("plugin 置き場を読めないため配送しません（#1764）: %s: %s", root, exc)
        return ()


def plugin_skills_dir(plugin: str, *, dog: str, home: Path | None = None) -> Path:
    """置き場の ``<plugin>/skills/``。Adapter が ``<plugin>:<leaf>`` として読ませる leaf の親。

    doggies の v2 plugin の skill も、``plugin_skills.deliver`` がここへ写す。CLI は
    ``--plugin-dir`` の ``skills/<leaf>/SKILL.md`` の 1 段しか見ない（入れ子は発見されない。2026-09-30 実測、
    CLI 2.1.233）ので、平らに並べた写しをここに置く。
    """
    return managed_plugins_dir(dog, home=home) / plugin / "skills"


def skill_dir(qualified_name: str, *, dog: str, home: Path | None = None) -> Path | None:
    """犬 ``dog`` の置き場にある ``<plugin>:<skill>`` の実体 dir。無ければ ``None``。

    preflight（「使えるか」の判定）と setup の ``is_ready`` が同じこの関数を通る。Adapter が読ませる
    レイアウト（``<plugin>/skills/<leaf>/SKILL.md``）を知るのはここだけ。
    """
    plugin, _, leaf = qualified_name.partition(":")
    if not plugin or not leaf:
        return None
    candidate = plugin_skills_dir(plugin, dog=dog, home=home) / leaf
    try:
        return candidate if (candidate / "SKILL.md").is_file() else None
    except OSError as exc:  # 読めない置き場は「無い」扱い（``plugin_dirs`` と同じ理由）
        log.warning("plugin 置き場を読めません（#1764）: %s: %s", candidate, exc)
        return None


def flat_skill_leaves(root: Path) -> dict[str, Path]:
    """``root`` の直下で ``SKILL.md`` を持つ葉（葉の名前 → dir）。v2 の葉は 1 段だけ（入れ子は見ない）。

    CLI は ``--plugin-dir`` の ``skills/<leaf>/SKILL.md`` の 1 段しか発見しない
    （``plugin_skills_dir``）。
    symlink の葉もここでは拾い、写すかどうかは ``sync_skill_leaves`` が判定する（拒否した理由を報告に残すため）。
    """
    try:
        if not root.is_dir():
            return {}
        return {child.name: child for child in sorted(root.iterdir()) if (child / "SKILL.md").is_file()}
    except OSError as exc:
        log.warning("plugin の skill の葉を読めません（#2373）: %s: %s", root, exc)
        return {}


def deliverable_leaves(found: dict[str, Path], root: Path) -> tuple[dict[str, Path], list[dict[str, str]]]:
    """``found`` のうち写してよい葉と、写さない葉の理由（``(accepted, [{leaf, reason}])``。#3274）。

    配送（``_sync_entry``）とおすすめ操作のカード（``PluginEntry.suggestions``）が同じ判定で葉を選ぶための入口で、
    判定は ``assets.leaf_refusal``（名前の規則、``root`` から葉までの途中と葉の中のリンク）。見るのは写し元だけで、
    写し先の状態で決まる ``unmanaged_leaf_exists`` は ``sync_skill_leaves`` が写すときに判定する。
    """
    from doggies.assets import leaf_refusal  # yaml を引き込むので遅らせる（probe_build は通らない）

    accepted: dict[str, Path] = {}
    refused: list[dict[str, str]] = []
    for name, leaf in sorted(found.items()):
        reason = leaf_refusal(name, leaf, root)
        if reason is None:
            accepted[name] = leaf
        else:
            refused.append({"leaf": name, "reason": reason})
    return accepted, refused


def family_delivery(
    manifest: dict[str, Any], checkout: Path
) -> list[tuple[dict[str, Any], dict[str, Path], list[dict[str, str]]]]:
    """宣言の family ごとの ``(family, 写す葉, 写さない葉の理由)``（宣言の順。#3274）。

    配送（``_sync_entry``）と、カード・``plugin validate`` の表示（``PluginEntry.families``）が同じ並びを使う。
    """
    from doggies.services.plugin_store import family_leaves

    return [(family, *deliverable_leaves(found, checkout)) for family, found in family_leaves(manifest, checkout)]


def _plugin_identity(entry: Any) -> dict[str, Any]:
    return {"name": entry.name, "version": entry.version, "revision": entry.revision, "kind": entry.kind}


def _sync_entry(entry: Any, *, home: Path | None) -> dict[str, Any]:
    """installed の plugin 1 つの葉を置き場へ揃え、その記録（名前だけ）を返す。

    全 family の葉を 1 回の sync で 1 つの置き場へ平らに写す（family ごとに sync すると、前の family の葉を
    「集合から外れた」として取り下げてしまう。#3274）。写すかどうかはカードと同じ ``deliverable_leaves`` で先に
    決め、写さない葉（リンクを含む物。family の dir がリンクならその family の葉すべて。憲章 1）は sync に渡さない。
    写せる葉が 1 つも無ければ写し先を作らず、前の写しを取り下げる。
    """
    from doggies.assets import SkillSync, sync_skill_leaves, withdraw_skill_leaves

    leaves: dict[str, Path] = {}
    refused_source: list[dict[str, str]] = []
    for _family, accepted, refused in family_delivery(entry.manifest or {}, entry.path):
        leaves.update(accepted)
        refused_source += refused
    dest = plugin_skills_dir(entry.name, dog=DELIVERY_DOG, home=home)
    record: dict[str, Any] = {
        **_plugin_identity(entry),
        "leaves": sorted([*leaves, *(r["leaf"] for r in refused_source)]),
        "dir": str(dest),
    }
    try:
        if leaves:
            result = sync_skill_leaves(dest, leaves, keep=(), source_root=entry.path, qualify=entry.name)
        else:
            # 葉が 1 つも無い（消えた）plugin は、前に写した物を取り下げる（空の plugin dir を turn に渡さない）
            result = withdraw_skill_leaves(dest) or SkillSync((), (), ())
    except (OSError, RuntimeError) as exc:
        log.warning("plugin の skill を置き場へ写せませんでした（#2373）: %s: %s", entry.name, exc)
        return {**record, "outcome": "failed", "names": [], "exception": type(exc).__name__, "message": str(exc)}
    return {
        **record,
        "outcome": "synced",
        "names": [f"{entry.name}:{leaf}" for leaf in result.delivered],
        "written": list(result.written),
        "unchanged": len(result.unchanged),
        "pruned": list(result.pruned),
        "refused": sorted(
            refused_source + [{"leaf": leaf, "reason": reason} for leaf, reason in result.refused],
            key=lambda r: r["leaf"],
        ),
    }


def _withdraw_orphans(installed: set[str], *, home: Path | None) -> list[dict[str, Any]]:
    """置き場のうち、doggies が写したのに今は installed でない plugin の写しを取り下げる。

    doggies が写した物の証は ``<plugin>/skills/.doggies/manifest.json``（``withdraw_skill_leaves`` が見る）。
    旧版の ``setup`` コマンドが置いた ``document-skills``（#2946 で撤去）は manifest を持たないので
    触らない（plugin の名前は ``-`` を含められるようになった（#3274）ので、守るのはこの印だけ）。
    """
    from doggies.assets import withdraw_skill_leaves
    from doggies.services.plugin_store import PLUGIN_NAME_RE

    managed = managed_plugins_dir(DELIVERY_DOG, home=home)
    if not managed.is_dir():
        return []
    withdrawn: list[dict[str, Any]] = []
    for plugin_dir in sorted(managed.iterdir()):
        if plugin_dir.name in installed or not PLUGIN_NAME_RE.fullmatch(plugin_dir.name):
            continue
        try:
            result = withdraw_skill_leaves(plugin_dir / "skills")
        except (OSError, RuntimeError) as exc:
            log.warning("入っていない plugin の写しを取り下げられませんでした（#2373）: %s: %s", plugin_dir, exc)
            withdrawn.append({"name": plugin_dir.name, "outcome": "failed", "exception": type(exc).__name__})
            continue
        if result is not None:
            withdrawn.append({"name": plugin_dir.name, "outcome": "withdrawn", "pruned": list(result.pruned)})
    return withdrawn


def deliver(*, home: Path | None = None, root: Path | None = None) -> DeliveryReport:
    """host の側: 入っている v2 の plugin の skill を置き場へ揃え、名前だけの報告を返す（例外は投げない）。

    ``root`` は plugin の本体の置き場（既定 ``~/.doggies/plugins``）、``home`` は managed の置き場の ``$HOME``
    （どちらも test の seam）。報告は ``outcome``（``delivered`` / ``failed``）・``reason``・
    ``plugins[{name, version, revision, kind, leaves, outcome, names, written, unchanged, pruned, refused}]``・
    ``rejected[{name, phase, detail_code}]``（installed でない plugin）・``withdrawn[{name, pruned}]``・
    ``duration_ms``。
    """
    from doggies.services import plugin_loader, plugin_store

    started = time.monotonic()
    report: DeliveryReport = {
        "v": REPORT_VERSION,
        "outcome": "delivered",
        "reason": None,
        "plugins": [],
        "rejected": [],
        "withdrawn": [],
    }
    try:
        entries = plugin_loader.assess(plugin_store.discover(root))
        installed = [e for e in entries if e.status == "installed"]
        report["rejected"] = [
            {"name": e.name, "phase": e.phase, "detail_code": e.detail_code} for e in entries if e.status != "installed"
        ]
        report["plugins"] = [_sync_entry(e, home=home) for e in installed]
        report["withdrawn"] = _withdraw_orphans({e.name for e in installed}, home=home)
    except Exception as exc:  # noqa: BLE001 — 配送の失敗で turn を止めない（候補に足さないだけ。報告に残す）
        log.warning("plugin の skill を配送できませんでした（#2373）: %s", exc)
        report["outcome"], report["reason"] = "failed", "delivery_error"
        report["exception"], report["message"] = type(exc).__name__, str(exc)
    report["duration_ms"] = _ms(started)
    return report


def encode(report: DeliveryReport) -> str:
    """argv に載せる 1 行の JSON（ASCII だけ。OS ごとの argv の符号化に左右されないように）。"""
    return json.dumps(report, ensure_ascii=True, separators=(",", ":"))


def decode(raw: str | None) -> DeliveryReport:
    """子の側: argv の報告を読む。無い・壊れている・版が違うときは、その旨の報告に置き換える（値は残さない）。"""
    if raw is None:
        return {"v": REPORT_VERSION, "outcome": "failed", "reason": "handoff_missing", "plugins": []}
    try:
        report = json.loads(raw)
    except json.JSONDecodeError:
        report = None
    if not isinstance(report, dict) or report.get("v") != REPORT_VERSION or not isinstance(report.get("plugins"), list):
        return {"v": REPORT_VERSION, "outcome": "failed", "reason": "handoff_invalid", "plugins": []}
    return report


def delivered_names(report: DeliveryReport) -> tuple[str, ...]:
    """報告のうち、host が置き場へ写せた ``<plugin>:<leaf>``。"""
    names: set[str] = set()
    for plugin in report.get("plugins") or []:
        if isinstance(plugin, dict) and plugin.get("outcome") == "synced":
            names |= {n for n in plugin.get("names") or [] if isinstance(n, str)}
    return tuple(sorted(names))


def candidate_names(report: DeliveryReport) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """子の側: husky の skill の候補に足す名前と、写したはずなのに置き場に見えない名前。

    置き場に実在するかは ``skill_dir``（preflight と同じ判定）で見る。
    """
    present: list[str] = []
    missing: list[str] = []
    for name in delivered_names(report):
        (present if skill_dir(name, dog=DELIVERY_DOG) is not None else missing).append(name)
    return tuple(present), tuple(missing)


def injected_roots(report: DeliveryReport, *, home: Path | None = None) -> tuple[Path, ...]:
    """子の側: この turn に見せる v2 plugin の置き場（``<plugin>`` dir。名前順）。

    報告に載った（host が写せた）plugin だけを返す。同じ置き場に旧版が残した公式 skill（``document-skills``。
    #2946 で撤去）は含めない。置き場に ``skills/`` が実在するものだけ。
    """
    plugins = sorted({name.partition(":")[0] for name in delivered_names(report)})
    root = managed_plugins_dir(DELIVERY_DOG, home=home)
    return tuple(d for d in (root / name for name in plugins) if (d / "skills").is_dir())


def root_skill_names(root: Path) -> tuple[str, ...]:
    """置き場の ``<plugin>`` dir にある skill の名前（``<plugin>:<leaf>``。写しの ``name:`` と同じ規則）。"""
    return tuple(f"{root.name}:{leaf}" for leaf in sorted(flat_skill_leaves(root / "skills")))


def managed_dir(name: str, *, home: Path | None = None) -> Path:
    """plugin ``name`` の写しの置き場（``~/.doggies/injections/husky/<name>/``）。

    ``name`` は呼び手が ``PLUGIN_NAME_RE`` で検査済み。
    """
    return managed_plugins_dir(DELIVERY_DOG, home=home) / name


def managed_dirs(name: str, *, home: Path | None = None) -> list[Path]:
    """各犬の置き場に残っている plugin ``name`` の写し（``injections/{dog}/<name>``）。

    犬の dir がリンク（symlink・ジャンクション）なら辿らない。
    """
    root = paths.injections_root(home)
    try:
        dogs = sorted(d for d in root.iterdir() if d.is_dir() and not paths.is_link(d)) if root.is_dir() else []
    except OSError as exc:
        log.warning("注入物の置き場を読めません（#2502）: %s: %s", root, exc)
        return []
    return [dog / name for dog in dogs if os.path.lexists(dog / name)]


def purge(name: str, *, home: Path | None = None) -> dict[str, Any]:
    """``doggies plugin remove --purge``: plugin ``name`` のために doggies が置き場に作った物をすべて消す（#2381）。

    写しを消すのは、各犬の ``~/.doggies/injections/{dog}/<name>/``（#2502。配送先は今 husky だけ＝``DELIVERY_DOG``）。
    doggies が写した葉は ``withdraw_skill_leaves`` で取り下げ、残った物（manifest に載らない古い写し・書き換えられて
    管理から外した葉・lock）も dir ごと消す。置き場は doggies 管理で利用者の物を置く場所ではない。名前は
    ``PLUGIN_NAME_RE`` に縛られ、``-`` を含めてよい（#3274）。旧版の ``setup`` コマンドが残した ``document-skills``
    （#2946 で撤去済みで、何も読まない）も、利用者がその名前を指して ``--purge`` したときだけ消える。
    置き場そのものが symlink なら辿らずに symlink だけを消す。

    返す記録（名前だけ）は husky の置き場の分: ``path``・``outcome``（``purged`` / ``absent``＝写しが無かった /
    ``failed``）・``pruned``（取り下げた葉）・``deleted_unmanaged``（manifest の外にあって消した物。``skills/<leaf>``
    などの相対名）・置き場が symlink だったら ``unlinked: true``・失敗なら ``exception``・``message``（例外は
    投げない）。他の犬の置き場にも写しがあれば ``other_dogs``（同じ形の記録の列）に載り、1 つでも失敗なら ``outcome`` は
    ``failed``。名前が ``PLUGIN_NAME_RE`` に合わなければ ``ValueError``（呼び手の検査漏れ）。
    """
    from doggies.services.plugin_store import PLUGIN_NAME_RE

    if not PLUGIN_NAME_RE.fullmatch(name):
        raise ValueError(f"plugin 名として使えません: {name!r}")
    primary = managed_dir(name, home=home)
    record = _purge_one(primary)
    others = [_purge_one(target) for target in managed_dirs(name, home=home) if target != primary]
    if others:
        record["other_dogs"] = others
        if any(o["outcome"] == "failed" for o in others):
            record["outcome"] = "failed"
        elif record["outcome"] == "absent":
            record["outcome"] = "purged"
    return record


def _purge_one(target: Path) -> dict[str, Any]:
    from doggies.assets import withdraw_skill_leaves

    record: dict[str, Any] = {"path": str(target), "outcome": "absent", "pruned": [], "deleted_unmanaged": []}
    try:
        if paths.is_link(target) or (target.exists() and not target.is_dir()):
            target.unlink()
            record.update(outcome="purged", unlinked=True)
            return record
        if not target.is_dir():
            return record
        skills = target / "skills"
        # skills がリンク（symlink・ジャンクション。#2999）なら取り下げ（manifest に従う削除）を参照先へ及ぼさない。
        # rmtree はリンクを辿らない
        if skills.is_dir() and not paths.is_link(skills):
            result = withdraw_skill_leaves(skills)
            record["pruned"] = list(result.pruned) if result is not None else []
            leftovers = [f"skills/{path.name}" for path in sorted(skills.iterdir())] if skills.is_dir() else []
        else:
            leftovers = ["skills"] if paths.is_link(skills) else []
        leftovers += [path.name for path in sorted(target.iterdir()) if path.name not in (_SYNC_LOCK, "skills")]
        record["deleted_unmanaged"] = leftovers
        shutil.rmtree(target)
    except OSError as exc:
        log.warning("plugin の写しを消せませんでした（#2381）: %s: %s", target, exc)
        record.update(outcome="failed", exception=type(exc).__name__, message=str(exc))
        return record
    record["outcome"] = "purged"
    return record
