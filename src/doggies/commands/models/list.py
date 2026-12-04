"""``doggies models list`` — list the effective AI model for every dog/stage.

Read-only introspection for the desktop UI (#1259). Emits, per stage, the
model declared by the stage frontmatter for the selected backend. Each entry's
source is therefore always ``frontmatter``.

No LLM call, no file write. Lists LLM models, hence the ``models`` group (#2432).
"""

from __future__ import annotations

import json

from doggies.services.jsonl_envelope import envelope
from doggies.commands import project_stages, chat_stages
from doggies.commands.doberman import stages as doberman_stages
from doggies.commands.shepherd import stages as shepherd_stages
from doggies.commands.husky import stages as husky_stages
from doggies.services.llm import registry
from doggies.services.llm.factory import unavailable_reason


def _split_name(name: str) -> tuple[str, str]:
    """``"shepherd-post-meeting"`` -> ``("shepherd", "post-meeting")``."""
    dog, _, stage = name.partition("-")
    return dog, stage


def collect_model_entries(
    project_dir: object = None, *, backend: str = "claude", backend_source: str = "default"
) -> list[dict]:
    """Build the per-stage model entries for every registered dog.

    ``source`` は「モデル名がどこから来たか」（常に frontmatter）で、``backend_source`` は
    「backend がどの設定層から来たか」（#2037）。別軸なので別キーで出す — 1 つに畳むと
    「モデルは frontmatter、backend は user 層」が表現できなくなる。
    """
    stage_map = registry.collect(
        shepherd_stages,
        husky_stages,
        doberman_stages,
        # 犬ではない実行主体の stage（``doggies project`` サーフェス・#1906）。トークンを
        # 使う stage が一覧から漏れると「どのモデルで動くか」を確かめる術が無くなる。
        project_stages,
        # 継続対話セッションのタイトル生成（#1963）。犬ではなく全犬共通の stage。
        chat_stages,
    )
    entries: list[dict] = []
    for name, spec in stage_map.items():
        dog, stage = _split_name(name)
        model = getattr(spec.models, backend)
        reason = unavailable_reason(spec, backend)
        entries.append(
            {
                "dog": dog,
                "stage": stage,
                "backend": backend,
                "backend_source": backend_source,
                "model": model,
                "available": reason is None,
                "unavailable_reason": reason,
                "impact": "この stage は起動できません" if reason else None,
                "remedy": "対応している backend を選んでください" if reason else None,
                "source": "frontmatter",
                "effort": spec.effort,
                "effort_source": "frontmatter" if spec.effort is not None else "provider_default",
            }
        )
    return entries


def run_models(
    project_dir: str = ".", *, backend: str = "claude", backend_source: str = "default", json_output: bool = False
) -> int:
    """List each dog/stage's effective model.

    ``project_dir`` is retained for CLI compatibility; frontmatter is authoritative.
    """
    entries = collect_model_entries(project_dir, backend=backend, backend_source=backend_source)

    if json_output:
        record = envelope("models_listed", {"models": entries})
        print(json.dumps(record, ensure_ascii=False))
        return 0

    width = max((len(f"{e['dog']}-{e['stage']}") for e in entries), default=0)
    for e in entries:
        label = f"{e['dog']}-{e['stage']}".ljust(width)
        model = e["model"] or "(unavailable)"
        effort = e["effort"] or "(provider default)"
        reason = f"  {e['unavailable_reason']}。{e['impact']}。{e['remedy']}" if not e["available"] else ""
        print(f"{label}  {model}  [{e['source']}]  effort={effort} [{e['effort_source']}]{reason}")
    return 0
