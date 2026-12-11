# SPDX-License-Identifier: Apache-2.0
"""The adapter seam: the only interfaces tools/ and compiler/ may depend on."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

ALL_REGIONS = "*"


@dataclass(frozen=True)
class Principal:
    name: str
    region_codes: list[str]

    def can_see(self, region_code: str) -> bool:
        return ALL_REGIONS in self.region_codes or region_code in self.region_codes


@dataclass
class ModelVersion:
    model_id: UUID
    root_mrid: UUID
    root_name: str
    case_kind: str
    region_code: str
    cim_updated_at: datetime
    telemetry_ts: datetime | None
    counts: dict[str, int]
    loads_measured: int
    loads_allocated: int
    loads_defaulted: int
    defaulted_impedances: int
    stale_switches: int
    allocation_ratio: float | None
    principal: str = ""
    warnings: list[str] = field(default_factory=list)
    modified: bool = False  # the session circuit was changed by set_control after compile
    der_overlay: list[dict[str, Any]] = field(default_factory=list)  # load_feeder der_overlay rows, as resolved

    def report(self) -> dict[str, Any]:
        d = asdict(self)
        if not d["der_overlay"]:
            d.pop("der_overlay")  # unchanged report for a feeder compiled without an overlay
        for k in ("model_id", "root_mrid"):
            d[k] = str(d[k])
        for k in ("cim_updated_at", "telemetry_ts"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


@dataclass
class StudyResult:
    study_id: UUID
    model_id: UUID
    tool: str
    inputs: dict[str, Any]
    data: dict[str, Any]
    warnings: list[str]
    duration_ms: int


@dataclass(frozen=True)
class Sample:
    tag: str
    ts: datetime
    value: float
    quality: int = 0
    source: int = 1


class TxCursor(Protocol):
    def copy_rows(self, table: str, rows: Iterable[tuple], on_conflict: str = "DO NOTHING") -> int: ...
    def upsert_latest(self, latest: Mapping[UUID, tuple[datetime, float, int, int]]) -> None: ...
    def upsert_switch_open(self, switches: Mapping[UUID, tuple[datetime, bool]]) -> None: ...


class HealthReporter(Protocol):
    """Optional: a DataSource or SnapshotMirror with this method adds its result to /healthz.

    The result must be JSON-serialisable. /healthz needs no authentication, so return nothing sensitive. The keys the
    core reports can't be replaced, except that `status` can turn a healthy server's "ok" into another value. The
    HTTP code stays the core's. The method runs in a worker thread on every probe.
    """

    def health(self) -> dict[str, Any]: ...


class DataSource(Protocol):
    rollup_table: str  # 'measurement_value_15m'
    source_name: str  # adapter name reported in meta.source, e.g. 'local'

    def query(self, sql: str, params: Mapping[str, Any], region_codes: list[str]) -> list[dict]: ...
    def load_tag_map(self) -> dict[str, tuple[UUID, str, UUID | None]]: ...  # tag -> (meas mrid, type, switch mrid)
    def tx(self) -> AbstractContextManager[TxCursor]: ...


class StudySink(Protocol):
    def write_model(self, m: ModelVersion) -> None: ...
    def write_result(self, r: StudyResult) -> None: ...  # called async, never blocks the tool response
    def recent(self, root_mrid: UUID, limit: int = 20) -> list[dict]: ...


class SnapshotMirror(Protocol):
    """Shares a session's snapshot directory between replicas that do not share a filesystem."""

    def push(self, session_id: str, local_dir: Path) -> None: ...
    def pull(self, session_id: str, local_dir: Path) -> bool: ...  # True when the session existed remotely


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Auth(Protocol):
    """Resolves the caller of every HTTP request except /healthz and /metrics.

    `request` is a Starlette Request without a readable body. `request.state.mcp_meta` is always a dict: the JSON-RPC
    message's `params._meta` on a POST, and {} when there is none (including GET and DELETE, which have no body, and
    invalid JSON or batches). It comes from the client and is read before authentication, so an adapter must
    authenticate the caller before trusting any of it.

    A session belongs to the `Principal.name` that opened it; any other name gets 404 for its ID. An adapter that takes
    the name from `mcp_meta` must therefore return the same name for the session's GET and DELETE requests, for
    example by remembering it per authenticated caller and `mcp-session-id`.
    """

    def principal(self, request: Any) -> Principal: ...  # raise AuthError(401|403)
