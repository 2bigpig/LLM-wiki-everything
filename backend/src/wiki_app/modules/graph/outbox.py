"""事务内登记可合并的图谱投影请求，并提供可靠领取状态。"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import md5
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.orm import Session

from wiki_app.models import GraphProjectionEvent, now

PROJECTION_EVENT_KIND = "projection_requested"
PROJECTION_RECONCILE_KIND = "projection_reconcile"
_PROJECTION_FORMAT = "2:"


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class ProjectionClaim:
    event_id: str
    aggregate_kind: str
    aggregate_id: str
    aggregate_version: int | None
    token: str


def event_id_for(aggregate_kind: str, aggregate_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"llm-wiki:graph-projection:{aggregate_kind}:{aggregate_id}"))


def projection_revision(session: Session) -> str:
    """对快照中的事实变更计算版本，队列领取和重试不改变它。"""
    revision = GraphProjectionEvent.payload["revision"].as_string()
    facts = GraphProjectionEvent.aggregate_kind != PROJECTION_RECONCILE_KIND
    if session.get_bind().dialect.name == "postgresql":
        value = GraphProjectionEvent.id + ":" + func.coalesce(revision, "")
        ordered = func.string_agg(value, aggregate_order_by(",", GraphProjectionEvent.id))
        return _PROJECTION_FORMAT + session.scalar(select(func.md5(func.coalesce(ordered, ""))).where(facts))
    rows = session.execute(select(GraphProjectionEvent.id, revision).where(facts).order_by(GraphProjectionEvent.id))
    return _PROJECTION_FORMAT + md5(",".join(f"{key}:{value or ''}" for key, value in rows).encode(),
                                    usedforsecurity=False).hexdigest()


def request_projection(
    session: Session,
    aggregate_kind: str,
    aggregate_id: str,
    aggregate_version: int | None = None,
    *,
    reason: str = "",
):
    """在当前业务事务内合并同一聚合的最新投影请求。"""
    event_id = event_id_for(aggregate_kind, aggregate_id)
    event = session.get(GraphProjectionEvent, event_id, with_for_update=True)
    payload = {"reasons": [reason] if reason else [], "revision": uuid4().hex}
    values = dict(
        id=event_id, aggregate_kind=aggregate_kind, aggregate_id=aggregate_id,
        aggregate_version=aggregate_version, event_kind=PROJECTION_EVENT_KIND,
        payload=payload, status="pending", scheduled_for=now(),
    )
    if event is None and session.get_bind().dialect.name == "postgresql":
        # 还没有事件行时，主键负责串行化第一次并发登记。
        session.execute(insert(GraphProjectionEvent).values(**values).on_conflict_do_nothing())
        event = session.get(GraphProjectionEvent, event_id, with_for_update=True, populate_existing=True)
    reasons = []
    if event is not None:
        reasons.extend(event.payload.get("reasons", []))
    if reason and reason not in reasons:
        reasons.append(reason)
    if event is None:
        event = GraphProjectionEvent(**values)
        session.add(event)
    else:
        if aggregate_version is not None:
            event.aggregate_version = max(event.aggregate_version or aggregate_version, aggregate_version)
        event.event_kind = PROJECTION_EVENT_KIND
        event.payload = {**payload, "reasons": reasons}
        event.status = "pending"
        event.claimed_at = None
        event.claim_token = None
        event.scheduled_for = now()
        event.processed_at = None
        event.error = None
        event.attempts = 0
    return event


def claim_event(session: Session, event_id: str, stale_after_seconds: float) -> ProjectionClaim | None:
    event = session.get(GraphProjectionEvent, event_id, with_for_update=True)
    if event is None:
        return None
    current = now()
    stale = event.status == "claimed" and event.claimed_at is not None and (
        current - _utc(event.claimed_at) >= timedelta(seconds=stale_after_seconds)
    )
    if event.status == "claimed" and not stale:
        return None
    if event.status == "processed" or event.status == "failed":
        return None
    if _utc(event.scheduled_for) is not None and _utc(event.scheduled_for) > current:
        return None
    token = str(uuid4())
    event.status = "claimed"
    event.claimed_at = current
    event.claim_token = token
    event.attempts = (event.attempts or 0) + 1
    return ProjectionClaim(event.id, event.aggregate_kind, event.aggregate_id, event.aggregate_version, token)


def pending_event_ids(session: Session, limit: int) -> list[str]:
    current = now()
    return list(session.scalars(
        select(GraphProjectionEvent.id)
        .where(
            GraphProjectionEvent.status == "pending",
            or_(GraphProjectionEvent.scheduled_for.is_(None), GraphProjectionEvent.scheduled_for <= current),
        )
        .order_by(GraphProjectionEvent.created_at, GraphProjectionEvent.id)
        .limit(limit)
    ))


def recover_stale(session: Session, stale_after_seconds: float, limit: int) -> int:
    cutoff = now() - timedelta(seconds=stale_after_seconds)
    rows = list(session.scalars(
        select(GraphProjectionEvent)
        .where(
            GraphProjectionEvent.status == "claimed",
            GraphProjectionEvent.claimed_at < cutoff,
        )
        .order_by(GraphProjectionEvent.claimed_at, GraphProjectionEvent.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ))
    for event in rows:
        event.status = "pending"
        event.claimed_at = None
        event.claim_token = None
        event.scheduled_for = now()
        event.error = "投影任务超时，已重新排队。"
    return len(rows)


def recover_failed(session: Session, limit: int) -> int:
    """重新派发已到期的失败事件。旧版本未设重试时间的失败事件也纳入恢复。"""
    current = now()
    rows = list(session.scalars(
        select(GraphProjectionEvent)
        .where(
            GraphProjectionEvent.status == "failed",
            or_(GraphProjectionEvent.scheduled_for.is_(None), GraphProjectionEvent.scheduled_for <= current),
        )
        .order_by(GraphProjectionEvent.scheduled_for.asc().nullsfirst(), GraphProjectionEvent.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ))
    for event in rows:
        event.status = "pending"
        event.scheduled_for = current
    return len(rows)


def mark_processed(session: Session, claim: ProjectionClaim) -> bool:
    event = session.get(GraphProjectionEvent, claim.event_id, with_for_update=True)
    if event is None or event.status != "claimed" or event.claim_token != claim.token:
        return False
    event.status = "processed"
    event.claimed_at = None
    event.claim_token = None
    event.scheduled_for = None
    event.processed_at = now()
    event.error = None
    return True


def mark_failed(
    session: Session,
    claim: ProjectionClaim,
    message: str,
    *,
    max_attempts: int,
    retry_wait_seconds: float,
) -> bool:
    event = session.get(GraphProjectionEvent, claim.event_id, with_for_update=True)
    if event is None or event.status != "claimed" or event.claim_token != claim.token:
        return False
    event.claimed_at = None
    event.claim_token = None
    event.error = message
    if event.attempts >= max_attempts:
        event.status = "failed"
        event.scheduled_for = now() + timedelta(seconds=max(60, retry_wait_seconds * 8))
    else:
        event.status = "pending"
        event.scheduled_for = now() + timedelta(
            seconds=retry_wait_seconds * min(event.attempts, 8)
        )
    return True
