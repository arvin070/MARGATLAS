"""M23 in-process typed message bus with a persistent log (``shared.py`` tables).

* **Delivery:** to ``agent:<id>`` (direct) or ``topic:<name>`` subscribers, synchronously, in arrival order.
* **Duplicates:** the message id is the primary key; a repeated message is acknowledged as a duplicate and never
  delivered twice.
* **Incompatible schemas:** a message whose payload schema major version differs from the bus's, or whose payload
  does not validate against its kind, is stored as rejected and answered with a ValidationFailure.
* **Out-of-order / missing information:** a handler raises ``Defer(waiting_for=[record keys])`` when what it needs is
  not in the shared context yet; the delivery is re-attempted as soon as such a record is written. ``drain()`` turns
  what is still waiting into MISSING_INFORMATION validation failures.
* **Replay recovery:** delivery state is persisted; a new bus over the same store (after an interrupted job)
  re-delivers every delivery that is not ``processed``, in arrival order. Handlers are idempotent because shared
  writes of identical content are no-ops and message ids are deterministic.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import and_, insert, select
from sqlalchemy.exc import IntegrityError

from ..contracts.agents import AgentEvidence
from ..contracts.common import _b32
from ..contracts.messaging import MESSAGE_SCHEMA_VERSION, PAYLOADS, AgentMessage, MessageKind
from .shared import (
    DELIVERIES,
    MESSAGES,
    SharedStateError,
    SharedStore,
    SharedSurveyContext,
    _next_arrival,
    now,
    set_delivery,
)

Handler = Callable[[AgentMessage, "BusHandle"], None]


class Defer(Exception):  # noqa: N818 - control flow
    def __init__(self, waiting_for: list[str], reason: str):
        super().__init__(reason)
        self.waiting_for, self.reason = waiting_for, reason


def message_id(*parts) -> str:
    return "amsg_" + _b32(hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).digest())


def task_id_for(run_id: str, agent: str) -> str:
    return "atk_" + _b32(hashlib.sha256(json.dumps([run_id, agent, "collaboration"]).encode()).digest())


@dataclass
class PublishResult:
    status: str  # delivered | duplicate | rejected
    message_id: str
    reason: str | None = None


class BusHandle:
    """What a handler gets: the shared context as its own principal, and publishing as itself."""

    def __init__(self, bus: MessageBus, agent: str, msg: AgentMessage):
        self.bus, self.agent, self.msg = bus, agent, msg
        self.ctx = bus.context.as_principal(agent)

    def publish(self, kind: MessageKind, destination: str, payload: dict, *, evidence: list[AgentEvidence] = (),
                correlation_id: str | None = None) -> PublishResult:  # fmt: skip
        return self.bus.send(self.agent, kind, destination, payload, evidence=list(evidence),
                             correlation_id=correlation_id or self.msg.correlation_id,
                             causation_id=self.msg.message_id)  # fmt: skip


class MessageBus:
    def __init__(
        self, store: SharedStore, survey_id: str, run_id: str, *, schema_version: str = MESSAGE_SCHEMA_VERSION
    ):
        self.store, self.survey_id, self.run_id = store, survey_id, run_id
        self.major = schema_version.split(".")[0]
        self.context = store.context(survey_id, "system")
        self.context.listeners.append(self._on_record)
        self.subs: dict[str, list[tuple[str, Handler]]] = {}
        self.sequence: dict[tuple[str, str], int] = {}
        self.stats = {"delivered": 0, "duplicates": 0, "rejected": 0, "deferred": 0, "redelivered": 0}
        self._delivering = False
        self._queue: list[str] = []

    # ------------------------------------------------------------------ subscriptions
    def subscribe(self, destination: str, agent: str, handler: Handler) -> None:
        self.subs.setdefault(destination, []).append((agent, handler))

    # ------------------------------------------------------------------ sending
    def envelope(self, source: str, kind: MessageKind, destination: str, payload: dict, *, evidence=(),
                 correlation_id: str, causation_id: str | None = None) -> AgentMessage:  # fmt: skip
        seq_key = (source, correlation_id)
        seq = self.sequence.get(seq_key, -1) + 1
        self.sequence[seq_key] = seq
        mid = message_id(self.survey_id, self.run_id, source, kind.value, destination, correlation_id, causation_id,
                         payload)  # fmt: skip
        return AgentMessage(message_id=mid, kind=kind, source=source, destination=destination,
                            survey_id=self.survey_id, run_id=self.run_id, task_id=task_id_for(self.run_id, source),
                            created_utc=now(), schema_version=MESSAGE_SCHEMA_VERSION, evidence=list(evidence),
                            correlation_id=correlation_id, causation_id=causation_id, sequence=seq,
                            payload=payload)  # fmt: skip

    def send(self, source, kind, destination, payload, *, evidence=(), correlation_id, causation_id=None):
        return self.publish(self.envelope(source, kind, destination, payload, evidence=evidence,
                                          correlation_id=correlation_id, causation_id=causation_id))  # fmt: skip

    def publish(self, msg: AgentMessage | dict) -> PublishResult:
        raw = msg if isinstance(msg, dict) else msg.model_dump(mode="json")
        try:
            m = AgentMessage.model_validate(raw)
        except ValidationError as e:
            self.stats["rejected"] += 1
            return PublishResult("rejected", str(raw.get("message_id")), f"envelope invalid: {e.errors()[0]['msg']}")
        if m.survey_id != self.survey_id:  # never stored in this survey's log
            self.stats["rejected"] += 1
            self._failure(m, "CROSS_SURVEY", f"message for survey {m.survey_id} sent to the bus of {self.survey_id}")
            return PublishResult("rejected", m.message_id, "cross-survey message")
        reason = None
        if m.schema_version.split(".")[0] != self.major:
            reason = ("SCHEMA_INCOMPATIBLE", f"payload schema {m.schema_version} is incompatible with "
                      f"{self.major}.x")  # fmt: skip
        else:
            try:
                PAYLOADS[m.kind].model_validate(m.payload)
            except ValidationError as e:
                reason = ("PAYLOAD_INVALID", f"{m.kind.value} payload invalid: {e.errors()[0]['msg']}")
        try:
            with self.store.engine.begin() as c:
                c.execute(insert(MESSAGES).values(
                    message_id=m.message_id, survey_id=m.survey_id, run_id=m.run_id, task_id=m.task_id, kind=m.kind.value,
                    source=m.source, destination=m.destination, correlation_id=m.correlation_id,
                    causation_id=m.causation_id, sequence=m.sequence, schema_version=m.schema_version,
                    status="rejected" if reason else "accepted", reject_reason=reason[1] if reason else None,
                    envelope=m.model_dump(mode="json"), received_utc=now(), arrival=_next_arrival(c, self.survey_id)))  # fmt: skip
        except IntegrityError:
            self.stats["duplicates"] += 1
            return PublishResult("duplicate", m.message_id)
        if reason:
            self.stats["rejected"] += 1
            self._failure(m, *reason)
            return PublishResult("rejected", m.message_id, reason[1])
        for agent, _h in self._subscribers(m.destination):
            set_delivery(self.store, m.message_id, agent, self.survey_id, "pending")
        self._queue.append(m.message_id)
        self._pump()
        return PublishResult("delivered", m.message_id)

    def _failure(self, subject: AgentMessage, code: str, detail: str) -> None:
        if subject.kind is MessageKind.validation_failure:
            return  # never answer a failure with a failure
        dest = (
            f"agent:{subject.source}"
            if not subject.source.startswith(("human:", "system"))
            else "topic:system.failures"
        )
        self.send("system", MessageKind.validation_failure, dest,
                  {"code": code, "subject_message_id": subject.message_id, "detail": detail},
                  correlation_id=subject.correlation_id, causation_id=subject.message_id)  # fmt: skip

    def _subscribers(self, destination: str) -> list[tuple[str, Handler]]:
        return list(self.subs.get(destination, []))

    # ------------------------------------------------------------------ delivery
    def _load(self, mid: str) -> AgentMessage:
        with self.store.engine.connect() as c:
            env = c.execute(select(MESSAGES.c.envelope).where(MESSAGES.c.message_id == mid)).scalar_one()
        return AgentMessage.model_validate(env)

    def _deliver(self, mid: str, agent: str, handler: Handler) -> None:
        m = self._load(mid)
        try:
            handler(m, BusHandle(self, agent, m))
        except Defer as d:
            self.stats["deferred"] += 1
            set_delivery(self.store, mid, agent, self.survey_id, "deferred", d.waiting_for, d.reason)
            return
        except SharedStateError as e:
            set_delivery(self.store, mid, agent, self.survey_id, "failed", None, f"{e.code}: {e}")
            self._failure(m, e.code if e.code in ("PERMISSION_DENIED", "IMMUTABLE_RECORD", "CROSS_SURVEY",
                                                  "MISSING_INFORMATION") else "HANDLER_ERROR", str(e))  # fmt: skip
            return
        except Exception as e:  # noqa: BLE001 - recorded; the bus keeps working
            set_delivery(self.store, mid, agent, self.survey_id, "failed", None, f"{type(e).__name__}: {e}")
            self._failure(m, "HANDLER_ERROR", f"{agent}: {type(e).__name__}: {e}")
            return
        set_delivery(self.store, mid, agent, self.survey_id, "processed")
        self.stats["delivered"] += 1

    def _pump(self) -> None:
        if self._delivering:
            return  # re-entrant publish from a handler: queued, delivered after the current one
        self._delivering = True
        try:
            while self._queue:
                mid = self._queue.pop(0)
                m = self._load(mid)
                for agent, h in self._subscribers(m.destination):
                    st = self._delivery_status(mid, agent)
                    if st in ("pending", "deferred_retry"):
                        self._deliver(mid, agent, h)
        finally:
            self._delivering = False

    def _delivery_status(self, mid: str, agent: str) -> str | None:
        with self.store.engine.connect() as c:
            return c.execute(select(DELIVERIES.c.status).where(and_(DELIVERIES.c.message_id == mid,
                                                                    DELIVERIES.c.subscriber == agent))).scalar()  # fmt: skip

    def _on_record(self, rec) -> None:
        """A record was written: re-attempt deliveries waiting for it."""
        key_any = f"{rec.namespace.value}/{rec.record_id}"
        with self.store.engine.connect() as c:
            rows = c.execute(select(DELIVERIES).where(and_(DELIVERIES.c.survey_id == self.survey_id,
                                                           DELIVERIES.c.status == "deferred"))).all()  # fmt: skip
        for r in rows:
            if any(w in (key_any, rec.key) for w in (r.waiting_for or [])):
                set_delivery(self.store, r.message_id, r.subscriber, self.survey_id, "deferred_retry")
                self.stats["redelivered"] += 1
                if r.message_id not in self._queue:
                    self._queue.append(r.message_id)
        self._pump()

    # ------------------------------------------------------------------ recovery and completion
    def replay(self) -> int:
        """Re-deliver every delivery that was not processed (after an interrupted job), in arrival order."""
        with self.store.engine.connect() as c:
            rows = c.execute(
                select(DELIVERIES.c.message_id, DELIVERIES.c.subscriber, DELIVERIES.c.status, MESSAGES.c.arrival)
                .join(MESSAGES, MESSAGES.c.message_id == DELIVERIES.c.message_id)
                .where(and_(DELIVERIES.c.survey_id == self.survey_id, DELIVERIES.c.status.in_(
                    ("pending", "deferred", "deferred_retry"))))
                .order_by(MESSAGES.c.arrival)
            ).all()  # fmt: skip
            # messages accepted but never given a delivery row (crash between insert and delivery)
            orphan = c.execute(
                select(MESSAGES.c.message_id, MESSAGES.c.destination).where(and_(
                    MESSAGES.c.survey_id == self.survey_id, MESSAGES.c.status == "accepted"))
                .order_by(MESSAGES.c.arrival)
            ).all()  # fmt: skip
        n = 0
        for mid, dest in orphan:
            for agent, _h in self._subscribers(dest):
                if self._delivery_status(mid, agent) is None:
                    set_delivery(self.store, mid, agent, self.survey_id, "pending")
                    self._queue.append(mid)
                    n += 1
        for mid, agent, st, _arr in rows:
            if st == "deferred":
                set_delivery(self.store, mid, agent, self.survey_id, "deferred_retry")
            if mid not in self._queue:
                self._queue.append(mid)
            n += 1
        self._pump()
        return n

    def drain(self) -> list[dict]:
        """Deliveries still waiting for information that never arrived become MISSING_INFORMATION failures."""
        with self.store.engine.connect() as c:
            rows = c.execute(select(DELIVERIES).where(and_(DELIVERIES.c.survey_id == self.survey_id,
                                                           DELIVERIES.c.status == "deferred"))).all()  # fmt: skip
        out = []
        for r in rows:
            m = self._load(r.message_id)
            set_delivery(self.store, r.message_id, r.subscriber, self.survey_id, "missing_information",
                         r.waiting_for, r.detail)  # fmt: skip
            self.send("system", MessageKind.validation_failure, f"agent:{r.subscriber}",
                      {"code": "MISSING_INFORMATION", "subject_message_id": r.message_id,
                       "record_key": (r.waiting_for or [None])[0], "detail": r.detail or "required information missing"},
                      correlation_id=m.correlation_id, causation_id=m.message_id)  # fmt: skip
            out.append({"message_id": r.message_id, "subscriber": r.subscriber, "waiting_for": r.waiting_for})
        return out

    # ------------------------------------------------------------------ inspection
    def messages(self, kind: MessageKind | None = None, status: str | None = None) -> list[dict]:
        q = select(MESSAGES).where(MESSAGES.c.survey_id == self.survey_id)
        if kind:
            q = q.where(MESSAGES.c.kind == kind.value)
        if status:
            q = q.where(MESSAGES.c.status == status)
        with self.store.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q.order_by(MESSAGES.c.arrival)).all()]

    def deliveries(self) -> list[dict]:
        with self.store.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(select(DELIVERIES).where(
                DELIVERIES.c.survey_id == self.survey_id)).all()]  # fmt: skip


__all__ = ["BusHandle", "Defer", "MessageBus", "PublishResult", "SharedSurveyContext", "message_id"]
