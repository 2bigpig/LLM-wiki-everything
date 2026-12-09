from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from sqlalchemy import select, text

from wiki_app import db
from wiki_app.models import Record, Source, WikiPage, WikiRevision
from wiki_app.modules.knowledge.history import (
    RestoreApplyRequest,
    RestoreConflict,
    RestorePreviewRequest,
    apply_restore,
    preview_restore,
)
from wiki_app.modules.knowledge.service import edit_personal, snapshot


@pytest.fixture
def history(environment):
    with db.transaction() as session:
        records = [Record(kind="text", title=name) for name in ("first", "second")]
        session.add_all(records)
        session.flush()
        sources = [Source(record_id=record.id, version=1, origin="body", ordinal=0,
                          text=record.title, method="text") for record in records]
        session.add_all(sources)
        session.flush()
        first, second = [source.id for source in sources]
        sections = [
            {"section_id": "historical-anchor", "id": "both", "heading": "Evidence",
             "content": "Joint conclusion", "source_ids": [first, second]},
            {"section_id": "historical-anchor", "id": "second", "heading": "Evidence",
             "content": "Independent conclusion", "source_ids": [second]},
        ]
        page = WikiPage(title="Example", title_key="example", version=2, personal="Current notes",
                        generated="Current body", source_ids=[second])
        session.add(page)
        session.flush()
        session.add(WikiRevision(page_id=page.id, version=1, actor="ai", change_note="Historical revision",
                                 generated="Joint conclusion\n\nIndependent conclusion", personal="Old notes",
                                 source_ids=[first, second], sections=sections))
        snapshot(session, page, "ai", "Current revision")
        return page.id, records[0].id, records[1].id, first, second


def preview(page_id, *, version=2, scope="body", revision=1):
    with db.read_snapshot() as session:
        return preview_restore(session, page_id, RestorePreviewRequest(version=version, revision=revision, scope=scope))


def apply(page_id, parsed_preview, **changes):
    data = parsed_preview.model_dump(include={"version", "revision", "scope", "token"})
    with db.transaction() as session:
        return apply_restore(session, page_id, RestoreApplyRequest(**(data | changes)))


def set_archive(record_id, archived=True):
    with db.transaction() as session:
        session.get(Record, record_id, with_for_update=True).archived = archived


def test_restore_supported_paragraphs_preserves_notes_anchors_and_history(history):
    page_id, record_id, _, first, second = history
    set_archive(record_id)
    plan = preview(page_id)
    assert preview(page_id).token == plan.token
    assert plan.can_apply and plan.personal == "Current notes"
    assert plan.impact.excluded_paragraph_count == 1
    assert plan.body["sections"] == [{
        "id": "historical-anchor", "heading": "Evidence", "paragraphs": [
            {"id": "second", "markdown": "Independent conclusion", "citation_ids": [second]},
        ],
    }]
    page = apply(page_id, plan)
    assert page.version == 3 and page.personal == "Current notes" and page.source_ids == [second]
    assert "Independent conclusion" in page.generated and "Joint conclusion" not in page.generated
    assert page.sections[0]["section_id"] == "historical-anchor" and page.sections[0]["id"] == "second"
    with db.read_snapshot() as session:
        original, before, after = session.scalars(select(WikiRevision).where(WikiRevision.page_id == page_id)
                                                  .order_by(WikiRevision.version)).all()
        assert original.source_ids == [first, second] and original.sections[0]["id"] == "both"
        assert before.generated == "Current body"
        assert after.actor == "restore" and after.sections == page.sections and after.personal == page.personal


def test_reactivated_evidence_invalidates_preview_without_page_version_change(history):
    page_id, record_id, _, first, second = history
    set_archive(record_id)
    plan = preview(page_id)
    set_archive(record_id, False)
    with pytest.raises(RestoreConflict) as conflict:
        apply(page_id, plan)
    latest = conflict.value.latest
    assert latest.version == plan.version == 2 and latest.token != plan.token
    assert latest.citation_ids == [first, second] and latest.impact.excluded_paragraph_count == 0
    assert apply(page_id, latest).source_ids == [first, second]


def test_unsupported_body_requires_explicit_notes_restore(history):
    page_id, first_record, second_record, _, second = history
    set_archive(first_record)
    set_archive(second_record)
    plan = preview(page_id, scope="body_and_notes")
    assert not plan.can_apply and plan.body == {"kind": "empty"}
    with pytest.raises(RestoreConflict) as conflict:
        apply(page_id, plan)
    assert conflict.value.code == "restore_unavailable"
    with pytest.raises(RestoreConflict) as conflict:
        apply(page_id, plan, scope="notes")
    assert conflict.value.code == "version_conflict"
    notes = preview(page_id, scope="notes")
    assert notes.can_apply and notes.impact.notes_changed
    page = apply(page_id, notes)
    assert page.personal == "Old notes" and page.generated == "Current body" and page.source_ids == [second]


def test_new_notes_conflict_and_latest_preview_can_restore_both(history):
    page_id, _, _, _, _ = history
    plan = preview(page_id, scope="body_and_notes")
    with db.transaction() as session:
        edit_personal(session, page_id, 2, "Another tab")
    with pytest.raises(RestoreConflict) as conflict:
        apply(page_id, plan)
    latest = conflict.value.latest
    assert latest.version == 3 and latest.current_personal == "Another tab" and latest.personal == "Old notes"
    with pytest.raises(RestoreConflict) as conflict:
        preview(page_id, scope="body_and_notes")
    assert conflict.value.latest == latest
    restored = apply(page_id, latest)
    assert restored.version == 4 and restored.personal == "Old notes" and "Joint conclusion" in restored.generated
    with pytest.raises(RestoreConflict):
        apply(page_id, latest)


def test_legacy_markdown_requires_all_citations(history):
    page_id, record_id, _, _, second = history
    assert preview(page_id, revision=2).body == {
        "kind": "legacy", "markdown": "Current body", "citation_ids": [second],
    }
    with db.transaction() as session:
        original = session.scalar(select(WikiRevision).where(WikiRevision.page_id == page_id, WikiRevision.version == 1))
        original.sections = None
    set_archive(record_id)
    plan = preview(page_id)
    assert not plan.can_apply and plan.impact.legacy_body_excluded
    assert plan.body == {"kind": "empty"}


def test_restore_waits_for_inactive_evidence_owner_before_revalidation(history):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL record row locks are required")
    page_id, record_id, _, first, second = history
    set_archive(record_id)
    plan = preview(page_id)
    request = RestoreApplyRequest(version=plan.version, revision=plan.revision, token=plan.token)
    backend_pid = Queue()

    def restore_while_record_is_locked():
        with db.transaction() as session:
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            backend_pid.put(session.scalar(text("SELECT pg_backend_pid()")))
            return apply_restore(session, page_id, request)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction() as writer:
            record = writer.get(Record, record_id, with_for_update=True)
            record.archived = False
            writer.flush()
            future = pool.submit(restore_while_record_is_locked)
            pid = backend_pid.get(timeout=5)
            deadline = monotonic() + 3
            while not writer.scalar(text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}):
                if future.done() or monotonic() >= deadline:
                    pytest.fail("restore did not wait for the transaction reactivating its evidence")
                sleep(0.02)
        with pytest.raises(RestoreConflict) as conflict:
            future.result(timeout=5)
    assert conflict.value.latest.citation_ids == [first, second]
    assert preview(page_id).version == plan.version
