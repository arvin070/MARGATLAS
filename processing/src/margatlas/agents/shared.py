"""M23 shared survey context and persistent message log (SQLAlchemy: PostgreSQL in the backend, an SQLite file next
to the runs in file mode). No broker: one laptop, one process, a few thousand messages per survey.

Rules enforced here, not by convention:
* **Survey scope:** a context and a bus are bound to one survey; every read filters by it; a write or message for
  another survey is refused (no cross-survey contamination).
* **Append-only versions:** a write adds version n+1 (optimistic concurrency: ``expected_version`` must match, and a
  unique key rejects a concurrent writer); identical content is a no-op (idempotent replay).
* **Immutability:** raw-data references, calibrations and human review decisions are write-once; a record whose
  latest version is ``human_verified`` cannot be superseded by an agent.
* **Permission boundaries:** each principal may write only its namespaces (WRITE_SCOPES); humans write only review
  decisions.
* **Lineage:** every record names the records, evidence and engine runs it came from; lineage inputs must exist in
  the same survey.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    and_,
    create_engine,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from ..contracts.common import DataStatus
from ..contracts.messaging import IMMUTABLE_NAMESPACES, Lineage, Namespace, SharedRecord

META = MetaData()
MESSAGES = Table(
    "agent_messages",
    META,
    Column("message_id", String(40), primary_key=True),
    Column("survey_id", String(40), nullable=False, index=True),
    Column("run_id", String(40), nullable=False),
    Column("task_id", String(40), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("source", String(80), nullable=False),
    Column("destination", String(80), nullable=False),
    Column("correlation_id", String(160), nullable=False),
    Column("causation_id", String(40)),
    Column("sequence", Integer, nullable=False),
    Column("schema_version", String(16), nullable=False),
    Column("status", String(16), nullable=False),  # accepted | rejected
    Column("reject_reason", String(400)),
    Column("envelope", JSON, nullable=False),
    Column("received_utc", DateTime(timezone=True), nullable=False),
    Column("arrival", Integer, nullable=False),  # arrival order within the survey (replay order)
)
DELIVERIES = Table(
    "agent_deliveries",
    META,
    Column("message_id", String(40), primary_key=True),
    Column("subscriber", String(80), primary_key=True),
    Column("survey_id", String(40), nullable=False, index=True),
    Column("status", String(24), nullable=False),  # pending | processed | deferred | failed | missing_information
    Column("waiting_for", JSON),
    Column("detail", String(2000)),
    Column("updated_utc", DateTime(timezone=True), nullable=False),
)
RECORDS = Table(
    "shared_records",
    META,
    Column("survey_id", String(40), primary_key=True),
    Column("namespace", String(32), primary_key=True),
    Column("record_id", String(120), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("record_type", String(64), nullable=False),
    Column("content", JSON, nullable=False),
    Column("content_sha256", String(64), nullable=False),
    Column("data_status", String(16), nullable=False),
    Column("producer", String(80), nullable=False),
    Column("source_message_id", String(40)),
    Column("lineage", JSON, nullable=False),
    Column("created_utc", DateTime(timezone=True), nullable=False),
    UniqueConstraint("survey_id", "namespace", "record_id", "version", name="uq_shared_record_version"),
)

N = Namespace
WRITE_SCOPES: dict[str, frozenset[Namespace]] = {
    "master_survey_orchestrator": frozenset({N.raw_data, N.calibration, N.configuration}),
    "sensor_fusion": frozenset({N.road_geometry, N.motion_events}),
    "road_condition_analysis": frozenset({N.motion_events}),
    "road_geometry": frozenset({N.road_geometry}),
    "road_damage": frozenset({N.visual_observations}),
    "infrastructure_asset": frozenset({N.visual_observations}),
    "computer_vision": frozenset({N.visual_observations}),
    "geospatial_intelligence": frozenset({N.geographic_estimates}),
    "evidence_verification": frozenset({N.verification}),
    "uncertainty_assessment": frozenset({N.uncertainty}),
    "historical_monitoring": frozenset({N.historical_observations}),
    "maintenance_planning": frozenset({N.recommendations}),
}
HUMAN_SCOPE = frozenset({N.review_decisions})


class SharedStateError(Exception):
    code = "SHARED_STATE"


class PermissionDenied(SharedStateError):
    code = "PERMISSION_DENIED"


class ImmutableRecord(SharedStateError):
    code = "IMMUTABLE_RECORD"


class CrossSurvey(SharedStateError):
    code = "CROSS_SURVEY"


class VersionConflict(SharedStateError):
    code = "VERSION_CONFLICT"


class MissingLineage(SharedStateError):
    code = "MISSING_INFORMATION"


def now() -> datetime:
    return datetime.now(UTC)


def content_sha(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def parse_key(key: str) -> tuple[str, str, int | None]:
    ns, rest = key.split("/", 1)
    rid, _, ver = rest.partition("@")
    return ns, rid, int(ver) if ver else None


class SharedStore:
    """The persistent tables. ``sqlite_file`` for file mode; ``engine`` for the backend's PostgreSQL (tables created
    by migration 0005)."""

    def __init__(self, engine: Engine):
        self.engine = engine

    @classmethod
    def sqlite_file(cls, path: Path) -> SharedStore:
        path.parent.mkdir(parents=True, exist_ok=True)
        eng = create_engine(f"sqlite:///{path}", connect_args={"timeout": 30, "check_same_thread": False})
        META.create_all(eng)
        return cls(eng)

    def context(self, survey_id: str, principal: str) -> SharedSurveyContext:
        return SharedSurveyContext(self, survey_id, principal)


def _row_to_record(r) -> SharedRecord:
    return SharedRecord(
        survey_id=r.survey_id, namespace=r.namespace, record_id=r.record_id, version=r.version,
        record_type=r.record_type, content=r.content, content_sha256=r.content_sha256, data_status=r.data_status,
        producer=r.producer, source_message_id=r.source_message_id, lineage=Lineage.model_validate(r.lineage),
        created_utc=r.created_utc if r.created_utc.tzinfo else r.created_utc.replace(tzinfo=UTC),
    )  # fmt: skip


class SharedSurveyContext:
    """One principal's view of one survey's shared records."""

    def __init__(self, store: SharedStore, survey_id: str, principal: str):
        self.store, self.survey_id, self.principal = store, survey_id, principal
        self.listeners: list = []  # callables(record) after a write (the bus re-delivers deferred messages)

    def as_principal(self, principal: str) -> SharedSurveyContext:
        c = SharedSurveyContext(self.store, self.survey_id, principal)
        c.listeners = self.listeners
        return c

    # ------------------------------------------------------------------ reads (always survey-scoped)
    def latest(self, namespace: Namespace | str, record_id: str) -> SharedRecord | None:
        ns = Namespace(namespace)
        with self.store.engine.connect() as c:
            r = c.execute(
                select(RECORDS).where(and_(RECORDS.c.survey_id == self.survey_id, RECORDS.c.namespace == ns.value,
                                           RECORDS.c.record_id == record_id)).order_by(RECORDS.c.version.desc()).limit(1)
            ).first()  # fmt: skip
        return _row_to_record(r) if r else None

    def get(self, key: str) -> SharedRecord | None:
        ns, rid, ver = parse_key(key)
        if ver is None:
            return self.latest(ns, rid)
        with self.store.engine.connect() as c:
            r = c.execute(select(RECORDS).where(and_(
                RECORDS.c.survey_id == self.survey_id, RECORDS.c.namespace == ns, RECORDS.c.record_id == rid,
                RECORDS.c.version == ver))).first()  # fmt: skip
        return _row_to_record(r) if r else None

    def list(self, namespace: Namespace | str | None = None) -> list[SharedRecord]:
        """Latest version of every record (of one namespace)."""
        q = select(RECORDS).where(RECORDS.c.survey_id == self.survey_id)
        if namespace is not None:
            q = q.where(RECORDS.c.namespace == Namespace(namespace).value)
        with self.store.engine.connect() as c:
            rows = c.execute(q.order_by(RECORDS.c.namespace, RECORDS.c.record_id, RECORDS.c.version)).all()
        latest: dict[tuple, object] = {}
        for r in rows:
            latest[(r.namespace, r.record_id)] = r
        return [_row_to_record(r) for r in latest.values()]

    def history(self, namespace: Namespace | str, record_id: str) -> list[SharedRecord]:
        with self.store.engine.connect() as c:
            rows = c.execute(select(RECORDS).where(and_(
                RECORDS.c.survey_id == self.survey_id, RECORDS.c.namespace == Namespace(namespace).value,
                RECORDS.c.record_id == record_id)).order_by(RECORDS.c.version)).all()  # fmt: skip
        return [_row_to_record(r) for r in rows]

    def trace(self, key: str, depth: int = 20) -> list[SharedRecord]:
        """The record and everything in its lineage, back to raw evidence."""
        out, seen, todo = [], set(), [key]
        while todo and depth:
            k = todo.pop(0)
            if k in seen:
                continue
            seen.add(k)
            r = self.get(k)
            if r is None:
                continue
            out.append(r)
            todo += r.lineage.inputs
            depth -= 1
        return out

    # ------------------------------------------------------------------ writes
    def _allowed(self, ns: Namespace) -> None:
        p = self.principal
        scope = HUMAN_SCOPE if p.startswith("human:") else WRITE_SCOPES.get(p, frozenset())
        if ns not in scope:
            raise PermissionDenied(f"{p} may not write namespace {ns.value}")

    def write(
        self,
        namespace: Namespace | str,
        record_id: str,
        record_type: str,
        content: dict,
        *,
        data_status: DataStatus | str,
        lineage: Lineage | None = None,
        expected_version: int | None = None,
        source_message_id: str | None = None,
    ) -> SharedRecord:
        ns = Namespace(namespace)
        self._allowed(ns)
        if content.get("survey_id") not in (None, self.survey_id):
            raise CrossSurvey(f"content belongs to survey {content.get('survey_id')}, context is {self.survey_id}")
        lin = lineage or Lineage()
        for k in lin.inputs:
            if self.get(k) is None:
                raise MissingLineage(f"lineage input {k} does not exist in survey {self.survey_id}")
        ds = DataStatus(data_status)
        if ds is DataStatus.human_verified and not self.principal.startswith("human:"):
            raise PermissionDenied("only a human reviewer can mark a record human_verified")
        sha = content_sha(content)
        cur = self.latest(ns, record_id)
        if cur is not None:
            if cur.content_sha256 == sha and cur.record_type == record_type:
                return cur  # idempotent: replaying a handler changes nothing
            if ns in IMMUTABLE_NAMESPACES:
                raise ImmutableRecord(f"{ns.value}/{record_id} is write-once")
            if cur.data_status is DataStatus.human_verified:
                raise ImmutableRecord(f"{cur.key} was verified by a human; agents cannot supersede it")
        version = (cur.version if cur else 0) + 1
        if expected_version is not None and (cur.version if cur else 0) != expected_version:
            raise VersionConflict(f"{ns.value}/{record_id}: expected version {expected_version}, found "
                                  f"{cur.version if cur else 0}")  # fmt: skip
        row = dict(survey_id=self.survey_id, namespace=ns.value, record_id=record_id, version=version,
                   record_type=record_type, content=content, content_sha256=sha, data_status=ds.value,
                   producer=self.principal, source_message_id=source_message_id,
                   lineage=lin.model_dump(mode="json"), created_utc=now())  # fmt: skip
        try:
            with self.store.engine.begin() as c:
                c.execute(insert(RECORDS).values(**row))
        except IntegrityError as e:  # a concurrent writer took this version
            raise VersionConflict(f"{ns.value}/{record_id}: version {version} written concurrently") from e
        rec = _row_to_record(type("R", (), row))
        for f in list(self.listeners):
            f(rec)
        return rec


def _next_arrival(c, survey_id: str) -> int:
    return (c.execute(select(func.max(MESSAGES.c.arrival)).where(MESSAGES.c.survey_id == survey_id)).scalar() or 0) + 1


def set_delivery(store: SharedStore, message_id: str, subscriber: str, survey_id: str, status: str,
                 waiting_for=None, detail=None) -> None:  # fmt: skip
    with store.engine.begin() as c:
        cur = c.execute(select(DELIVERIES.c.status).where(and_(DELIVERIES.c.message_id == message_id,
                                                               DELIVERIES.c.subscriber == subscriber))).first()  # fmt: skip
        vals = dict(status=status, waiting_for=waiting_for, detail=(detail or "")[:2000] or None, updated_utc=now())
        if cur is None:
            c.execute(
                insert(DELIVERIES).values(message_id=message_id, subscriber=subscriber, survey_id=survey_id, **vals)
            )
        else:
            c.execute(update(DELIVERIES).where(and_(DELIVERIES.c.message_id == message_id,
                                                    DELIVERIES.c.subscriber == subscriber)).values(**vals))  # fmt: skip
