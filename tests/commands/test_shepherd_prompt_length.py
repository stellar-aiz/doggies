"""Shepherd の指示文を Husky・Doberman と同じ数え方で見張る（#3724）。"""

import pytest

from doggies.commands.shepherd.doctor import doctor_spec
from doggies.commands.shepherd.stages import ALL_STAGES, SHEPHERD_DOCTOR
from doggies.services.llm.ports import StageSpec

from tests.prompt_length import LIMIT, count

# 診断は実行時に共有の索引と手引きルートが加わる。
_STAGES = tuple(doctor_spec() if spec is SHEPHERD_DOCTOR else spec for spec in ALL_STAGES)


@pytest.mark.parametrize("spec", _STAGES, ids=[spec.name for spec in _STAGES])
def test_shepherd_prompt_is_within_the_limit(spec: StageSpec):
    length = count(spec.system_prompt)
    assert length <= LIMIT, f"{spec.name} が {length} 字（上限 {LIMIT} 字）"
