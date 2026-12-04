from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import RunState


class BlindGroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    dataset_id: UUID
    name: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")


class WindowRegistrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: UUID
    window_samples: int = Field(ge=5, le=8)


class StrokeBatchItem(BaseModel):
    id: UUID
    ordinal: int
    holdout_cycles: list[str]
    published: bool


class Clearance(BaseModel):
    complete: bool
    eligible: bool
    outcomes: list[str]
    threshold: float


class RegistrationItem(BaseModel):
    id: UUID
    group_id: UUID
    window_samples: int
    state: RunState
    attempts: int
    failure: str | None
    created_at: datetime
    finished_at: datetime | None
    stroke_batch: StrokeBatchItem
    outcome: str
    report: dict[str, Any] | None


class BlindGroupItem(BaseModel):
    id: UUID
    dataset_id: UUID
    name: str
    state: str
    created_at: datetime
    unsealed_at: datetime | None
    stroke_batches: list[StrokeBatchItem]
    registrations: list[RegistrationItem]
    clearance: Clearance


class BlindRelease(BaseModel):
    release_id: UUID
    resource: str
    dataset_id: UUID
    dataset_sha256: str
    threshold: float
    releases: list[dict[str, Any]]
