from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from sqlalchemy import delete, event

from wiki_app import db
from wiki_app.errors import AppError
from wiki_app.models import CaptureInput, Record, RecordSourceUse, Resource, Source, WikiPage
from wiki_app.modules.knowledge.discovery import backfill_wiki_index, list_wiki, sync_page_index

STAMP = datetime(2026, 10, 1, tzinfo=timezone.utc)


def make_page(
    session, identifier, title, *, sections=None, generated="", source_ids=(), updated=STAMP
):
    page = WikiPage(
        id=identifier,
        title=title,
        title_key=title.casefold(),
        sections=sections,
        generated=generated,
        source_ids=list(source_ids),
        updated_at=updated,
    )
    session.add(page)
    return page


def source(session, identifier, *, reused=False):
    record = Record(id=f"r-{identifier}", title=identifier, kind="text", version=2 if reused else 1)
    session.add(record)
    session.flush()
    item = Source(
        id=identifier,
        record_id=record.id,
        version=1,
        origin="text",
        ordinal=0,
        text="Original evidence",
        method="text",
    )
    session.add(item)
    session.flush()
    if reused:
        resource = Resource(identity=identifier, kind="text", label=identifier)
        session.add(resource)
        session.flush()
        capture = CaptureInput(
            record_id=record.id,
            version=2,
            resource_id=resource.id,
            origin="text",
            kind="text",
            label=identifier,
        )
        session.add(capture)
        session.flush()
        session.add(RecordSourceUse(source_id=item.id, version=2, input_id=capture.id))
    return record


def paragraph(heading, content, *sources, section_id=None):
    section = {"heading": heading, "content": content, "source_ids": list(sources)}
    if section_id:
        section["section_id"] = section_id
    return section


def listing(q="", *, sort=None, cursor=None, limit=24, page_ids=None):
    with db.read_snapshot() as session:
        return list_wiki(session, q=q, sort=sort, cursor=cursor, limit=limit, page_ids=page_ids)


def test_dependencies_checked_before_ranking_total_excerpts_and_window(environment):
    with db.transaction() as session:
        source(session, "a")
        source(session, "b", reused=True)
        source(session, "c")
        hidden = make_page(
            session,
            "00",
            "Withdrawn",
            sections=[
                paragraph("Omitted heading", "private needle discovery", "a", "c"),
            ],
        )
        partial = make_page(
            session,
            "01",
            "Mixed page",
            sections=[
                paragraph("Omitted heading", "private needle discovery", "a", "c"),
                paragraph(
                    "Included heading",
                    "🙌 **needle** [details](https://example.org/secret)",
                    "b",
                    section_id="included",
                ),
                paragraph(
                    "Malformed",
                    "unsupported needle discovery",
                ),
            ],
        )
        other = make_page(
            session, "02", "Other page", sections=[paragraph("Included", "needle discovery", "b")]
        )
        for page in (hidden, partial, other):
            assert sync_page_index(session, page)
        session.get(Record, "r-a").archived = True

    first = listing("needle discovery", limit=1)
    assert first["total"] == 2
    assert [item["id"] for item in first["items"]] == ["02"]
    second = listing("needle discovery", limit=1, cursor=first["next_cursor"])
    assert second["total"] == 2
    assert second["next_cursor"] is None
    (item,) = second["items"]
    assert item["id"] == "01"
    assert item["body_status"] == "structured"
    assert item["evidence_count"] == 1
    assert item["excerpt"] == "🙌 needle details"
    assert item["match"] == {
        "section_id": "included",
        "heading": "Included heading",
        "snippet": "🙌 needle details",
        "highlights": [[3, 9]],
    }
    assert listing("private")["total"] == 0
    assert listing("Withdrawn")["items"][0]["body_status"] == "empty"
    with db.transaction() as session:
        session.execute(delete(RecordSourceUse).where(RecordSourceUse.source_id == "b"))
    assert listing("needle")["total"] == 0


def test_title_alias_legacy_and_full_identifier_matches(environment):
    with db.transaction() as session:
        source(session, "a")
        pages = [
            make_page(session, "01", "RAG"),
            make_page(session, "02", "检索增强生成（RAG）"),
            make_page(
                session,
                "03",
                "Reference",
                generated="## 重排序\n\nRAG uses ZX-104.2. and ABC_123.\n\n[来源 1](/records/one#source-a)",
                source_ids=["a"],
            ),
            make_page(
                session,
                "04",
                "Broader references",
                sections=[paragraph("Codes", "ZX-104.21 ABC_1234", "a")],
            ),
        ]
        pages[3].personal = "personal-only"
        for page in pages:
            sync_page_index(session, page)

    assert [item["id"] for item in listing("ＲＡＧ")["items"]] == ["01", "02", "03"]
    assert [item["id"] for item in listing("Retrieval-Augmented Generation")["items"]] == [
        "01",
        "02",
    ]
    for query in ("ZX-104.2", "ABC_123", "重排序", "Codes ABC_123"):
        (item,) = listing(query)["items"]
        assert item["id"] == "03"
        assert item["body_status"] == "legacy"
        assert item["match"]["section_id"] is None
        assert item["match"]["highlights"]
        assert "source-a" not in item["match"]["snippet"]
    assert listing("personal-only")["total"] == 0
    with db.transaction() as session:
        session.execute(delete(Source).where(Source.id == "a"))
    assert listing("重排序")["total"] == 0
    assert listing("Reference")["items"][0]["excerpt"] is None


def test_backfill_resumes_and_keyset_covers_full_library(environment):
    with db.transaction() as session:
        source(session, "a")
        for idx in range(160):
            make_page(
                session,
                f"p-{idx:03d}",
                f"Entry {idx}",
                sections=[paragraph("Topic", "original keyword", "a")],
            )
    assert backfill_wiki_index(db.engine) == 160
    assert backfill_wiki_index(db.engine) == 0
    seen = []
    cursor = None
    while True:
        page = listing("keyword", cursor=cursor, limit=24)
        assert page["total"] == 160
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [f"p-{idx:03d}" for idx in range(160)]

    cursor = listing("keyword", limit=1, page_ids={"p-001", "p-000"})["next_cursor"]
    assert (
        listing(" KEYWORD ", cursor=cursor, page_ids=["p-000", "p-001", "p-001"])["items"][0]["id"]
        == "p-001"
    )
    for query, sort, scope in (
        ("changed", None, {"p-000", "p-001"}),
        ("keyword", "updated", {"p-000", "p-001"}),
        ("keyword", None, {"p-000"}),
        ("keyword", None, None),
    ):
        with pytest.raises(AppError) as exc:
            listing(query, sort=sort, cursor=cursor, page_ids=scope)
        assert exc.value.code == "invalid_cursor"
    assert listing(page_ids=[])["items"] == []

    with db.transaction() as session:
        changed = session.get(WikiPage, "p-000")
        changed.personal = "notes only"
        assert not sync_page_index(session, changed)
        changed.sections = [paragraph("Latest", "replacement phrase", "a")]
        changed.updated_at = STAMP + timedelta(days=1)
        assert sync_page_index(session, changed)
        stale = session.get(WikiPage, "p-001")
        stale.sections = []
        stale.updated_at = STAMP + timedelta(hours=1)
    assert backfill_wiki_index(db.engine) == 1
    assert backfill_wiki_index(db.engine) == 0
    assert listing("keyword")["total"] == 158
    assert listing("replacement")["items"][0]["id"] == "p-000"
    assert listing()["items"][0]["id"] == "p-000"


def test_postgres_backfill_observes_concurrent_body_write(environment):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("Row-lock interleaving requires PostgreSQL")
    with db.transaction() as session:
        source(session, "a")
        make_page(
            session,
            "p-001",
            "Competing writers",
            sections=[paragraph("Initial", "obsolete phrase", "a")],
        )

    acquiring_lock = Event()

    def observe_lock(_conn, _cursor, statement, *_args):
        if "FOR UPDATE" in statement and "wiki_pages" in statement:
            acquiring_lock.set()

    event.listen(db.engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            with db.transaction() as session:
                page = session.get(WikiPage, "p-001", with_for_update=True)
                acquiring_lock.clear()
                page.sections = [paragraph("New", "replacement phrase", "a")]
                assert sync_page_index(session, page)
                pending = worker.submit(backfill_wiki_index, db.engine)
                assert acquiring_lock.wait(timeout=10)
                assert not pending.done()
            assert pending.result(timeout=10) == 0
    finally:
        event.remove(db.engine, "before_cursor_execute", observe_lock)

    assert listing("obsolete")["total"] == 0
    assert listing("replacement")["items"][0]["id"] == "p-001"
