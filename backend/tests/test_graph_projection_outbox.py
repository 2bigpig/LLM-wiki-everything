"""图谱投影待办的合并、领取、超时和重试行为。"""

from datetime import timedelta

from wiki_app import db
from wiki_app.models import GraphProjectionEvent, now
from wiki_app.modules.graph.outbox import (
    claim_event,
    event_id_for,
    mark_failed,
    mark_processed,
    recover_stale,
    request_projection,
)


def test_projection_requests_coalesce_by_aggregate(environment):
    with db.transaction() as session:
        request_projection(session, "record", "record-1", 1, reason="capture")
        request_projection(session, "record", "record-1", 2, reason="topics")

    with db.SessionLocal() as session:
        event = session.get(GraphProjectionEvent, event_id_for("record", "record-1"))
        assert event.status == "pending"
        assert event.aggregate_version == 2
        assert event.payload == {"reasons": ["capture", "topics"]}


def test_stale_claim_can_be_recovered_and_old_claim_cannot_complete(environment):
    with db.transaction() as session:
        request_projection(session, "wiki", "page-1", 3, reason="wiki")
    with db.transaction() as session:
        claim = claim_event(session, event_id_for("wiki", "page-1"), 30)
        assert claim is not None
        event = session.get(GraphProjectionEvent, claim.event_id)
        event.claimed_at = now() - timedelta(seconds=60)

    with db.transaction() as session:
        assert recover_stale(session, 30, 10) == 1
    with db.transaction() as session:
        fresh = claim_event(session, event_id_for("wiki", "page-1"), 30)
        assert fresh is not None
        assert not mark_processed(session, claim)
        assert mark_processed(session, fresh)

    with db.SessionLocal() as session:
        event = session.get(GraphProjectionEvent, event_id_for("wiki", "page-1"))
        assert event.status == "processed"
        assert event.claim_token is None


def test_failed_projection_requeues_with_backoff_until_limit(environment):
    with db.transaction() as session:
        request_projection(session, "record", "record-2", reason="relation")
    with db.transaction() as session:
        claim = claim_event(session, event_id_for("record", "record-2"), 30)
        assert claim is not None
        assert mark_failed(session, claim, "投影失败", max_attempts=3, retry_wait_seconds=1)

    with db.SessionLocal() as session:
        event = session.get(GraphProjectionEvent, event_id_for("record", "record-2"))
        assert event.status == "pending"
        assert event.attempts == 1
        assert event.scheduled_for is not None

    with db.transaction() as session:
        event = session.get(GraphProjectionEvent, event_id_for("record", "record-2"))
        event.scheduled_for = now()
        claim = claim_event(session, event.id, 30)
        assert claim is not None
        event.scheduled_for = now()
        assert mark_failed(session, claim, "投影失败", max_attempts=2, retry_wait_seconds=1)

    with db.SessionLocal() as session:
        event = session.get(GraphProjectionEvent, event_id_for("record", "record-2"))
        assert event.status == "failed"
        assert event.attempts == 2
