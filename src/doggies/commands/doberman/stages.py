"""Doberman stages: chat uses reframe, digest is its tool-free auxiliary stage, reflect is the patrol's own turn."""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


DOBERMAN_REFRAME = load_stage_manifest("doberman-reframe")
DOBERMAN_DIGEST = load_stage_manifest("doberman-digest")
DOBERMAN_REFLECT = load_stage_manifest("doberman-reflect")
DOBERMAN_TAG_MINUTES = load_stage_manifest("doberman-tag-minutes")
DOBERMAN_TAG_WORK = load_stage_manifest("doberman-tag-work")
DOBERMAN_TAG_DATA = load_stage_manifest("doberman-tag-data")
DOBERMAN_TAG_DATA_FOLDER = load_stage_manifest("doberman-tag-data-folder")
DOBERMAN_INDEX = load_stage_manifest("doberman-index")
DOBERMAN_BURY = load_stage_manifest("doberman-bury")


ALL_STAGES: tuple[StageSpec, ...] = (
    DOBERMAN_REFRAME,
    DOBERMAN_DIGEST,
    DOBERMAN_REFLECT,
    DOBERMAN_TAG_MINUTES,
    DOBERMAN_TAG_WORK,
    DOBERMAN_TAG_DATA,
    DOBERMAN_TAG_DATA_FOLDER,
    DOBERMAN_INDEX,
    DOBERMAN_BURY,
)
