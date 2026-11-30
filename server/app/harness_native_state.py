"""Strict status contract for the read-only native Jobs/Terminal state RPCs.

This is the receipt side of ``server/harness/workspace_plugin.ts`` only.  The
Node projection already fails the whole batch when a ``JobView`` is ownerless or
foreign, and reads terminals only for the exact live Agent.  The models here
independently prove that a receipt is for the expected session, is bounded in
time, and does not disguise an ``available:false`` service as an empty
registry.

Deliberately absent: any session lease, lifecycle, scheduler, supervisor,
retention, PTY, producer or model path.  Nothing here starts a job, allocates a
terminal, reads output, sends input or prompts the model.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PINNED_COMMIT = "fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159"
# The child and host share one machine clock.  A receipt older (or newer) than
# this cannot prove the live registry state at the decision point.
MAX_RECEIPT_AGE_MS = 30_000
MAX_ITEMS = 200
LIVE_JOB_STATUSES = frozenset({"running", "stopping"})
LIVE_TERMINAL_STATUS = "running"


class LeaseStateError(RuntimeError):
    """The official state is unavailable, stale, foreign or otherwise unproven."""


class _JobOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    total: int = Field(ge=0)
    earliest: int = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.earliest > self.total:
            raise ValueError("job output cursor is beyond its total")
        return self


class JobView(BaseModel):
    """Status-only projection of one official JobView; no output/result/cursor."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    kind: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=4096)
    status: Literal["running", "stopping", "completed", "killed", "failed"]
    progress: str | None = Field(default=None, max_length=1024)
    detail: str | None = Field(default=None, max_length=4096)
    startedAt: int = Field(ge=0)
    finishedAt: int | None = Field(default=None, ge=0)
    output: _JobOutput

    @field_validator("progress", "detail")
    @classmethod
    def present_text(cls, value):
        # Missing is represented by the default; an explicit JSON null is not a
        # valid official projection and must not silently become "absent".
        if value is None:
            raise ValueError("optional projection text cannot be null")
        return value

    @model_validator(mode="after")
    def coherent(self):
        terminal = self.status in {"completed", "killed", "failed"}
        if terminal:
            if self.finishedAt is None or self.progress is not None:
                raise ValueError("terminal job must carry finishedAt and no progress")
        elif self.finishedAt is not None or self.detail is not None:
            raise ValueError("live job must not carry terminal fields")
        if self.finishedAt is not None and self.finishedAt < self.startedAt:
            raise ValueError("job finished before it started")
        return self


class JobsStateReceipt(BaseModel):
    """Exact ``workspace-jobs-state/v1`` receipt; bounded and live-only."""

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)
    schema_: Literal["workspace-jobs-state/v1"] = Field(alias="schema")
    sourceCommit: Literal["fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159"]
    sessionId: str = Field(min_length=1, max_length=128)
    liveOnly: Literal[True]
    observedAt: int = Field(ge=0, le=10**15)
    available: bool
    jobs: list[JobView] = Field(max_length=MAX_ITEMS)

    @field_validator("liveOnly", mode="before")
    @classmethod
    def exact_live_only(cls, value):
        if value is not True:
            raise ValueError("liveOnly must be the boolean true")
        return value

    @model_validator(mode="after")
    def coherent(self):
        if not self.available and self.jobs:
            raise ValueError("unavailable Jobs state cannot carry records")
        return self


class TerminalStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["running", "exited"]
    exitCode: int | None = Field(default=None, ge=0, le=255)
    signal: str | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def coherent(self):
        present = self.model_fields_set
        if self.kind == "running":
            if "exitCode" in present or "signal" in present:
                raise ValueError("running terminal cannot carry exit status")
        elif "exitCode" not in present or "signal" not in present:
            raise ValueError("exited terminal must carry exitCode and signal")
        return self


class TerminalView(BaseModel):
    """Status-only projection of one official PTY session; never pid/scrollback."""

    model_config = ConfigDict(extra="forbid", strict=True)
    sessionId: str = Field(pattern=r"^pty-[1-9][0-9]{0,9}$")
    name: str | None = Field(default=None, min_length=1, max_length=256)
    type: str = Field(min_length=1, max_length=64)
    status: TerminalStatus

    @field_validator("name")
    @classmethod
    def present_name(cls, value):
        if value is None:
            raise ValueError("optional terminal name cannot be null")
        return value


class TerminalStateReceipt(BaseModel):
    """Exact ``workspace-terminal-state/v1`` receipt; bounded and live-only."""

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)
    schema_: Literal["workspace-terminal-state/v1"] = Field(alias="schema")
    sourceCommit: Literal["fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159"]
    sessionId: str = Field(min_length=1, max_length=128)
    liveOnly: Literal[True]
    observedAt: int = Field(ge=0, le=10**15)
    available: bool
    terminals: list[TerminalView] = Field(max_length=MAX_ITEMS)

    @field_validator("liveOnly", mode="before")
    @classmethod
    def exact_live_only(cls, value):
        if value is not True:
            raise ValueError("liveOnly must be the boolean true")
        return value

    @model_validator(mode="after")
    def coherent(self):
        if not self.available and self.terminals:
            raise ValueError("unavailable terminal state cannot carry records")
        return self


@dataclass(frozen=True)
class OwnedResource:
    """Normalized status plus the exact owner the host verified it against."""

    id: str
    status: str
    owner: str | None


@dataclass(frozen=True)
class OfficialSessionState:
    """Verified live-only snapshot for exactly one Harness session."""

    session_id: str
    observed_at: int
    jobs: tuple[OwnedResource, ...] = ()
    terminals: tuple[OwnedResource, ...] = ()

    @property
    def live_jobs(self) -> int:
        return sum(item.status in LIVE_JOB_STATUSES for item in self.jobs)

    @property
    def live_terminals(self) -> int:
        return sum(item.status == LIVE_TERMINAL_STATUS for item in self.terminals)

    @property
    def live_count(self) -> int:
        return self.live_jobs + self.live_terminals


def state_from_receipts(
    jobs: JobsStateReceipt,
    terminals: TerminalStateReceipt,
    *,
    session_id: str,
    now_ms: int,
) -> OfficialSessionState:
    """Validate both receipts and normalize them to one owned live snapshot.

    The Node projection already fails the whole batch when any JobView has a
    missing or foreign owner and reads terminals only for the exact live Agent.
    This host check independently proves the receipt is for the expected
    session, is bounded in time, and is not an ``available:false`` response
    disguised as an empty registry.
    """
    for receipt in (jobs, terminals):
        if receipt.sessionId != session_id:
            raise LeaseStateError("official state receipt belongs to another session")
        if abs(now_ms - receipt.observedAt) > MAX_RECEIPT_AGE_MS:
            raise LeaseStateError("official state receipt is stale")
        if not receipt.available:
            raise LeaseStateError("official Jobs/Terminal service is unavailable")
    return OfficialSessionState(
        session_id=session_id,
        observed_at=min(jobs.observedAt, terminals.observedAt),
        jobs=tuple(OwnedResource(item.id, item.status, session_id) for item in jobs.jobs),
        terminals=tuple(
            OwnedResource(item.sessionId, item.status.kind, session_id)
            for item in terminals.terminals
        ),
    )
