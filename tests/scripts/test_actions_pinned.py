"""secret を渡す third-party action は commit SHA で参照する（#2917）。

守るのは「上流がタグを動かしても、repo の secret が別のコードに渡らない」こと。固定するのは:

1. **Dependabot の allow に挙げた action は、workflow でも composite action でも、全出現が 40 桁 SHA
   参照で、同じ行にタグのコメントがある**。allow が固定対象の唯一の正本で、Dependabot はこの
   コメントを見て SHA とタグを揃えて更新する
2. **workflow の step が `secrets.` を third-party action の with / env に直接渡すなら同じ規則**。
   composite action の内側は secret が `inputs.*` で届くので文字列では検出できない。そこは 1 が担う

対象外: `actions/` org の公式 action と、secret を受け取らない third-party action（#2917 の範囲 A）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
ACTION_DIR = REPO_ROOT / ".github" / "actions"
DEPENDABOT_PATH = REPO_ROOT / ".github" / "dependabot.yml"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# `uses: owner/repo@ref # v1.2.3`。yaml.safe_load はコメントを落とすので生テキストから拾う。
USES_LINE_RE = re.compile(r"^\s*-?\s*uses:\s*\"?([^\s\"]+)\"?[ \t]*(#[ \t]*v\d+(?:\.\d+)*)?[ \t]*$", re.M)


class Use(NamedTuple):
    file: str
    name: str  # owner/repo、または ./ で始まる repo 内 action
    ref: str
    receives_secret: bool  # step の with / env の値に secrets. を含む
    tag_comment: bool  # 全出現の行末に # v1.2.3 がある

    @property
    def third_party(self) -> bool:
        return not (self.name.startswith("actions/") or self.name.startswith("./"))


def uses_in(file: str, text: str, steps: list[dict]) -> list[Use]:
    commented = {}
    for uses, comment in USES_LINE_RE.findall(text):
        commented[uses] = commented.get(uses, True) and bool(comment)
    found = []
    for step in steps:
        uses = step.get("uses")
        if not isinstance(uses, str):
            continue
        target, _, ref = uses.partition("@")
        name = target if target.startswith("./") else "/".join(target.split("/")[:2])
        values = [*map(str, (step.get("with") or {}).values()), *map(str, (step.get("env") or {}).values())]
        found.append(Use(file, name, ref, any("secrets." in v for v in values), commented.get(uses, False)))
    return found


def workflow_steps(data: dict) -> list[dict]:
    return [s for job in (data.get("jobs") or {}).values() for s in job.get("steps") or []]


def collect_uses() -> list[Use]:
    sources = [(p, workflow_steps) for p in sorted(WORKFLOW_DIR.glob("*.yml"))]
    sources += [
        (p, lambda d: (d.get("runs") or {}).get("steps") or []) for p in sorted(ACTION_DIR.glob("*/action.yml"))
    ]
    uses: list[Use] = []
    for path, steps_of in sources:
        text = path.read_text(encoding="utf-8")
        uses += uses_in(str(path.relative_to(REPO_ROOT)), text, steps_of(yaml.safe_load(text) or {}))
    return uses


def pinned_names() -> set[str]:
    """固定対象の正本は dependabot.yml の allow。"""
    data = yaml.safe_load(DEPENDABOT_PATH.read_text(encoding="utf-8"))
    actions = next(u for u in data["updates"] if u["package-ecosystem"] == "github-actions")
    assert actions["directory"] == "/"
    return {a["dependency-name"] for a in actions["allow"]}


def violations(uses: list[Use], pinned: set[str]) -> list[str]:
    """SHA 固定が要るのに満たしていない参照を、理由つきで返す。"""
    out = []
    for u in uses:
        if not (u.name in pinned or (u.third_party and u.receives_secret)):
            continue
        if not SHA_RE.match(u.ref):
            out.append(f"{u.file}: {u.name}@{u.ref} は 40 桁の commit SHA で参照する")
        elif not u.tag_comment:
            out.append(f"{u.file}: {u.name}@{u.ref[:8]} の行末にタグのコメント（# v1.2.3）が要る")
    return out


# --- AC-1 / AC-3 / AC-4: 実物の workflow と dependabot.yml ----------------------


def test_ac4_dependabot_allow_names_the_secret_receivers():
    assert pinned_names() == {"tauri-apps/tauri-action"}


def test_ac1_ac3_pinned_actions_are_referenced_by_sha_everywhere():
    uses = collect_uses()
    pinned = pinned_names()
    assert {u.name for u in uses} >= pinned, "固定対象の action が repo から消えたら allow も見直す"
    assert violations(uses, pinned) == []


# --- AC-5: トリップワイヤが実際に落ちる -------------------------------------


def _violations_of(step: str) -> list[str]:
    text = f"jobs:\n  j:\n    steps:\n      - {step}\n"
    return violations(uses_in("x.yml", text, workflow_steps(yaml.safe_load(text))), {"openai/codex-action"})


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ("uses: openai/codex-action@v1", "タグ参照"),
        ("uses: openai/codex-action@bdf19a4a223ec2549a3e2274a0cf61556bc07675", "コメント無し"),
        ("uses: openai/codex-action@bdf19a4a223ec2549a3e2274a0cf61556bc07675 # latest", "タグでないコメント"),
        ("uses: some/other-action@v3\n        with:\n          token: ${{ secrets.X }}", "secret を渡す新顔"),
        ("uses: some/other-action@v3\n        env:\n          TOKEN: ${{ secrets.X }}", "env 経由の secret"),
    ],
)
def test_ac5_tripwire_rejects_unpinned_secret_receivers(step, reason):
    assert _violations_of(step), reason


@pytest.mark.parametrize(
    "step",
    [
        "uses: openai/codex-action@bdf19a4a223ec2549a3e2274a0cf61556bc07675 # v1.13",
        "uses: actions/checkout@v7\n        with:\n          token: ${{ secrets.X }}",  # 公式は範囲外
        "uses: some/other-action@v3",  # secret を渡さない third-party は範囲外
        "uses: ./.github/actions/notify-slack-failure\n        with:\n          slack-bot-token: ${{ secrets.X }}",
    ],
)
def test_ac5_tripwire_accepts_pinned_or_out_of_scope(step):
    assert _violations_of(step) == []


def test_ac5_same_uses_twice_needs_the_comment_on_both_lines():
    uses = "uses: openai/codex-action@bdf19a4a223ec2549a3e2274a0cf61556bc07675"
    text = f"jobs:\n  j:\n    steps:\n      - {uses} # v1.13\n      - {uses}\n"
    assert violations(uses_in("x.yml", text, workflow_steps(yaml.safe_load(text))), {"openai/codex-action"})
