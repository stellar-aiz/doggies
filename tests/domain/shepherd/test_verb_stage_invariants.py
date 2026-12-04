"""Shepherd の verb → 1-* flat stages 契約。"""

from doggies.commands.shepherd.stages import (
    ALL_STAGES,
    SHEPHERD_BACKYARD_CHAT,
    SHEPHERD_CORRECT,
    SHEPHERD_DOCTOR,
    SHEPHERD_DOCTOR_GITHUB_ISSUE,
    SHEPHERD_LEAD,
    SHEPHERD_MEETING_DIAGRAM,
    SHEPHERD_POST_MEETING,
    SHEPHERD_PRE_MEETING,
)


VERB_STAGES = {
    "listen": (
        SHEPHERD_PRE_MEETING,
        SHEPHERD_BACKYARD_CHAT,
        SHEPHERD_POST_MEETING,
        SHEPHERD_MEETING_DIAGRAM,
    ),
    "lead": (SHEPHERD_LEAD,),
    "correct": (SHEPHERD_CORRECT,),
    "doctor": (SHEPHERD_DOCTOR,),
    "doctor-github-issue": (SHEPHERD_DOCTOR_GITHUB_ISSUE,),
}


def test_every_verb_has_flat_registered_stages():
    for stages in VERB_STAGES.values():
        assert stages
        assert all(stage in ALL_STAGES for stage in stages)
        assert all(not isinstance(stage, (list, tuple)) for stage in stages)


def test_stage_bodies_have_no_phase_layer():
    for stage in ALL_STAGES:
        assert "\n## Phase " not in stage.system_prompt
        assert "\n## フェーズ" not in stage.system_prompt
