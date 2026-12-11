"""A rebuildable search projection of current Wiki body candidates and their dependencies."""

import base64
import hashlib
import json
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from functools import lru_cache
from html import unescape
from posixpath import normpath
from urllib.parse import unquote, urlsplit

from sqlalchemy import (
    DateTime,
    Integer,
    String,
    and_,
    bindparam,
    case,
    delete,
    func,
    insert,
    literal,
    literal_column,
    or_,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from wiki_app.errors import AppError
from wiki_app.models import (
    Record,
    RecordSourceUse,
    Source,
    WikiPage,
    WikiPageIndex,
    WikiParagraphDependency,
    WikiParagraphIndex,
    WikiParagraphLink,
)
from wiki_app.modules.capture.evidence import source_in_version

INDEX_VERSION = 2
BATCH_SIZE = 64
SNIPPET_LENGTH = 180
MAX_TERMS = 16
IDENTIFIERS = re.compile(
    r"(?<![a-z0-9_+.-])[a-z0-9_+]+(?:[.-][a-z0-9_+]+)*(?![a-z0-9_+-])", re.I | re.ASCII
)


def _digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def _alias_key(key: str) -> str | None:
    from wiki_app.modules.capture.topic_aliases import CANONICAL_KEYS

    if key in CANONICAL_KEYS:
        return CANONICAL_KEYS[key]
    bracketed = re.fullmatch(r"(.+?)\s*\(([^()]+)\)", key)
    if bracketed:
        name, abbreviation = (part.strip() for part in bracketed.groups())
        canonical = CANONICAL_KEYS.get(name)
        if canonical and canonical == CANONICAL_KEYS.get(abbreviation):
            return canonical
    return None


def _plain(markdown: str) -> str:
    text = re.sub(r"\[(?:来源\s*\d+)\]\(/records/[^)]*#source-[^)]*\)", "", markdown)
    text = re.sub(r"!?\[([^\]\n]*)\]\([^\n)]*\)", r"\1", text)
    text = re.sub(r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>", " ", text, flags=re.I | re.S)
    text = re.sub(r"</?[a-zA-Z][\w-]*(?:\s[^<>]*)?/?>", " ", text)
    text = re.sub(r"(?m)^\s{0,3}(?:```[^\n]*|~~~[^\n]*|#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)", "", text)
    text = re.sub(r"(\*{1,3}|~~|`+)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    text = re.sub(r"(?<!\w)(_+)(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)
    return " ".join(unescape(text).split()).replace("\x00", "")


def _tokens(text: str, *, query=False) -> list[str]:
    from wiki_app.modules.knowledge.service import title_key
    from wiki_app.modules.search.service import QUERY_CONNECTORS, identifier_query, terms

    normalized = title_key(text)
    identifiers = list(
        dict.fromkeys(
            value
            for value in IDENTIFIERS.findall(normalized)
            if len(value) <= 512 and identifier_query(value)
        )
    )
    lexical = (
        IDENTIFIERS.sub(
            lambda match: " " if identifier_query(match.group()) else match.group(), normalized
        )
        if query
        else normalized
    )
    words = terms(lexical)
    if query:
        identifiers = identifiers[:MAX_TERMS]
        words = ([word for word in words if word not in QUERY_CONNECTORS] or words)[
            : MAX_TERMS - len(identifiers)
        ]
    # Encode lexemes so the PostgreSQL parser preserves the same tokens as SQLite.
    return ["i" + value.encode().hex() for value in identifiers] + [
        "w" + word.encode().hex() for word in words if len(word.encode()) <= 512
    ]


def _paragraphs(page: WikiPage):
    from wiki_app.modules.knowledge.service import section_ids, valid_section

    if page.sections is None:
        if (
            page.generated.strip()
            and isinstance(page.source_ids, list)
            and page.source_ids
            and all(isinstance(source, str) and source for source in page.source_ids)
        ):
            yield None, None, page.generated, page.source_ids
        return
    if isinstance(page.sections, list):
        sections = [section for section in page.sections if valid_section(section)]
        for section in section_ids(page.id, sections):
            yield (
                section["section_id"],
                section["heading"],
                section["content"],
                section["source_ids"],
            )


@lru_cache(maxsize=1)
def _link_parser():
    from markdown_it import MarkdownIt

    parser = MarkdownIt("default", {"html": False, "linkify": False, "breaks": True}).disable("image")
    validate = parser.validateLink
    parser.validateLink = lambda href: validate(href) and bool(re.match(r"^(?:https?://|/(?!/)|#)", href, re.I))
    return parser


def _wiki_link_targets(markdown: str) -> set[str]:
    if "[" not in markdown:
        return set()
    targets = set()
    for block in _link_parser().parse(markdown):
        for token in block.children or ():
            if token.type != "link_open":
                continue
            href = token.attrGet("href")
            if not isinstance(href, str) or not href.startswith("/") or href.startswith("//"):
                continue
            route = re.fullmatch(r"/([^/]+)/([^/]+)", normpath(urlsplit(href).path))
            if not route:
                continue
            try:
                prefix, target = (unquote(segment, errors="strict") for segment in route.groups())
            except UnicodeDecodeError:
                continue
            if (prefix.lower() == "wiki" and len(target) <= 36 and target not in (".", "..")
                and not any(char in "/\\?#" or ord(char) < 32 for char in target)):
                targets.add(target)
    return targets


def sync_page_index(session: Session, page: WikiPage) -> bool:
    """Update the projection in the transaction that writes or locks the page."""
    from wiki_app.modules.knowledge.service import title_key

    session.flush()
    key = title_key(page.title)
    alias = _alias_key(key)
    paragraphs = list(_paragraphs(page))
    fingerprint = _digest([INDEX_VERSION, page.title, alias, paragraphs, page.sections is None])
    projected = session.get(WikiPageIndex, page.id, populate_existing=True)
    if projected is not None and projected.fingerprint == fingerprint:
        return False

    if projected is None:
        projected = WikiPageIndex(page_id=page.id)
        session.add(projected)
    else:
        session.execute(
            delete(WikiParagraphDependency).where(WikiParagraphDependency.page_id == page.id)
        )
        session.execute(delete(WikiParagraphIndex).where(WikiParagraphIndex.page_id == page.id))
    projected.fingerprint = fingerprint
    projected.title_key = key
    projected.alias_key = alias
    projected.search_text = " ".join(_tokens(page.title))
    session.flush()

    rows = []
    dependencies = []
    links = []
    for position, (section_id, heading, markdown, source_ids) in enumerate(paragraphs):
        plain = _plain(markdown)
        heading = _plain(heading) if heading is not None else None
        rows.append(
            dict(
                page_id=page.id,
                position=position,
                section_id=section_id,
                heading=heading,
                plain_text=plain,
                search_text=" ".join(_tokens(f"{heading or ''} {plain}")),
            )
        )
        dependencies.extend(
            dict(page_id=page.id, position=position, source_id=source_id)
            for source_id in dict.fromkeys(source_ids)
        )
        links.extend(
            dict(page_id=page.id, position=position, target_page_id=target)
            for target in _wiki_link_targets(markdown) - {page.id}
        )
    if rows:
        session.execute(insert(WikiParagraphIndex), rows)
        session.execute(insert(WikiParagraphDependency), dependencies)
    if links:
        session.execute(insert(WikiParagraphLink), links)
    return True


def backfill_wiki_index(engine: Engine) -> int:
    """Reconcile in ID-ordered batches, reading authority only after acquiring its lock."""
    from wiki_app.modules.graph.outbox import request_projection

    after = None
    updated = 0
    with Session(engine) as session:
        high_watermark = session.scalar(select(func.max(WikiPage.id)))
    if high_watermark is None:
        return updated

    while True:
        with Session(engine) as session, session.begin():
            if engine.dialect.name == "sqlite":
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            batch = select(WikiPage).where(WikiPage.id <= high_watermark)
            if after is not None:
                batch = batch.where(WikiPage.id > after)
            pages = list(
                session.scalars(batch.order_by(WikiPage.id).limit(BATCH_SIZE).with_for_update())
            )
            if not pages:
                return updated
            for page in pages:
                if sync_page_index(session, page):
                    updated += 1
                    request_projection(session, "wiki", page.id, page.version, reason="wiki_index_backfilled")
            after = pages[-1].id


def _term_match(column, terms, identifier_count, postgres):
    if postgres:
        config = literal_column("'simple'")
        return func.to_tsvector(config, column).bool_op("@@")(
            func.to_tsquery(config, bindparam("fts_query", type_=String))
        )
    required = terms[:identifier_count] if identifier_count else terms
    padded = literal(" ") + column + literal(" ")
    matches = [func.instr(padded, term) > 0 for term in required]
    return and_(*matches) if identifier_count else or_(*matches)


def _relevance(column, terms):
    padded = literal(" ") + column + literal(" ")
    return sum(case((padded.contains(term), 1), else_=0) for term in terms)


def _dependencies(paragraph):
    dependency = WikiParagraphDependency.__table__
    return (
        select(dependency.c.source_id)
        .where(
            dependency.c.page_id == paragraph.c.page_id,
            dependency.c.position == paragraph.c.position,
        )
        .correlate(paragraph)
    )


def _live(paragraph):
    dependencies = _dependencies(paragraph)
    active = (
        select(Source.id)
        .join(Record)
        .where(
            Source.id == WikiParagraphDependency.source_id,
            Record.archived.is_(False),
            Record.deleted_at.is_(None),
            source_in_version(Record.version),
        )
        .correlate(WikiParagraphDependency.__table__)
        .exists()
    )
    return and_(dependencies.exists(), ~dependencies.where(~active).exists())


def visible_page_evidence(page_ids=None):
    dependency = WikiParagraphDependency
    active = and_(Record.id.is_not(None), or_(
        Source.version == Record.version, RecordSourceUse.source_id.is_not(None),
    ))
    evidence = (
        select(
            dependency.page_id,
            dependency.source_id,
            Record.id.label("record_id"),
            func.coalesce(RecordSourceUse.input_id, Source.input_id).label("input_id"),
            func.min(case((active, 1), else_=0)).over(
                partition_by=(dependency.page_id, dependency.position),
            ).label("visible"),
        )
        .select_from(dependency)
        .outerjoin(Source, Source.id == dependency.source_id)
        .outerjoin(Record, and_(
            Record.id == Source.record_id,
            Record.archived.is_(False),
            Record.deleted_at.is_(None),
        ))
        .outerjoin(RecordSourceUse, and_(
            RecordSourceUse.source_id == Source.id, RecordSourceUse.version == Record.version,
        ))
    )
    if page_ids is not None:
        evidence = evidence.where(dependency.page_id.in_(page_ids))
    rows = evidence.subquery()
    return select(rows.c.page_id, rows.c.source_id, rows.c.record_id, rows.c.input_id).where(rows.c.visible == 1)


def pages_sharing_sources(session, source_ids):
    paragraph = WikiParagraphIndex.__table__
    return session.scalars(select(paragraph.c.page_id).join_from(paragraph, WikiParagraphDependency).where(
        WikiParagraphDependency.source_id.in_(source_ids), _live(paragraph),
    ).distinct())


def wiki_link_relations(session, page_id):
    links = WikiParagraphLink.__table__
    paragraph = WikiParagraphIndex.__table__
    origin = links.join(paragraph, and_(
        paragraph.c.page_id == links.c.page_id, paragraph.c.position == links.c.position,
    ))
    target = paragraph.alias("target_paragraph")
    readable_target = select(1).where(target.c.page_id == links.c.target_page_id, _live(target)).exists()
    outgoing = select(links.c.target_page_id, literal("outgoing")).select_from(origin).where(
        links.c.page_id == page_id, links.c.target_page_id != page_id, _live(paragraph), readable_target,
    )
    incoming = select(links.c.page_id, literal("incoming")).select_from(origin).where(
        links.c.target_page_id == page_id, links.c.page_id != page_id, _live(paragraph),
    )
    return session.execute(outgoing.union(incoming))


def _matches(has_alias, terms, identifier_count, scope, postgres):
    title = WikiPageIndex.__table__
    paragraph = WikiParagraphIndex.__table__
    exact = title.c.title_key == bindparam("title_key", type_=String)
    title_scores = [(exact, 400)]
    if has_alias:
        title_scores.append((title.c.alias_key == bindparam("alias_key", type_=String), 300))
    title_matches = [match for match, _ in title_scores]
    if terms:
        title_matches.append(_term_match(title.c.search_text, terms, identifier_count, postgres))
    title_hit = select(
        title.c.page_id,
        literal(None, type_=Integer).label("position"),
        case(*title_scores, else_=200 + _relevance(title.c.search_text, terms)).label("score"),
    ).where(or_(*title_matches))
    if scope is not None:
        title_hit = title_hit.where(title.c.page_id.in_(scope))
    if not terms:
        return title_hit.subquery()

    body_hit = select(
        paragraph.c.page_id,
        paragraph.c.position,
        (100 + _relevance(paragraph.c.search_text, terms)).label("score"),
    ).where(
        _term_match(paragraph.c.search_text, terms, identifier_count, postgres),
        _live(paragraph),
    )
    if scope is not None:
        body_hit = body_hit.where(paragraph.c.page_id.in_(scope))
    hits = title_hit.union_all(body_hit).subquery()
    ranked = select(
        hits,
        func.row_number()
        .over(partition_by=hits.c.page_id, order_by=(hits.c.score.desc(), hits.c.position))
        .label("rank"),
    ).subquery()
    return (
        select(ranked.c.page_id, ranked.c.position, ranked.c.score)
        .where(ranked.c.rank == 1)
        .subquery()
    )


def _cursor(value, binding):
    try:
        if len(value) > 512:
            raise ValueError
        data = json.loads(
            base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        )
        stored_binding, score, updated, page_id = data
        if stored_binding != binding or type(score) is not int or not 0 <= score <= 400:
            raise ValueError
        if not isinstance(page_id, str) or not 0 < len(page_id) <= 36:
            raise ValueError
        return score, datetime.fromisoformat(updated), page_id
    except (ValueError, TypeError, UnicodeError) as exc:
        raise AppError("Wiki 分页游标不适用于当前查询。", "invalid_cursor") from exc


def _encode_cursor(row, binding):
    data = json.dumps(
        [binding, row.score, row.updated_at.isoformat(), row.id], separators=(",", ":")
    )
    return base64.urlsafe_b64encode(data.encode()).decode().rstrip("=")


@lru_cache(maxsize=128)
def _listing_statement(search, has_alias, term_count, identifier_count, scoped, postgres, sort, paginated):
    pages = WikiPage.__table__
    scope = bindparam("scope", type_=String, expanding=True) if scoped else None
    terms = tuple(bindparam(f"term_{index}", type_=String) for index in range(term_count))
    base = select(
        pages.c.id,
        pages.c.title,
        pages.c.updated_at,
        literal(0).label("score"),
        literal(None, type_=Integer).label("position"),
    )
    if search:
        hits = _matches(has_alias, terms, identifier_count, scope, postgres)
        base = base.with_only_columns(
            pages.c.id, pages.c.title, pages.c.updated_at, hits.c.score, hits.c.position
        ).join(
            hits,
            hits.c.page_id == pages.c.id,
        )
    elif scope is not None:
        base = base.where(pages.c.id.in_(scope))
    candidates = base.cte("wiki_candidates")
    totals = select(func.count().label("total")).select_from(candidates).cte("wiki_total")

    order = (candidates.c.updated_at.desc(), candidates.c.id)
    window = select(candidates)
    if paginated:
        updated = bindparam("after_updated", type_=DateTime(timezone=True))
        page_id = bindparam("after_id", type_=String)
        older = or_(
            candidates.c.updated_at < updated,
            and_(candidates.c.updated_at == updated, candidates.c.id > page_id),
        )
        if sort == "relevance":
            score = bindparam("after_score", type_=Integer)
            older = or_(candidates.c.score < score, and_(candidates.c.score == score, older))
        window = window.where(older)
    if sort == "relevance":
        order = (candidates.c.score.desc(), *order)
    window = window.order_by(*order).limit(bindparam("window_size", type_=Integer)).cte("wiki_window")

    paragraph = WikiParagraphIndex.__table__
    dependency = WikiParagraphDependency.__table__
    visible = (
        select(paragraph.c.page_id, paragraph.c.position)
        .join(window, window.c.id == paragraph.c.page_id)
        .where(
            _live(paragraph),
        )
        .cte("wiki_visible")
    )
    summaries = (
        select(
            visible.c.page_id,
            func.min(visible.c.position).label("first_position"),
            func.count(func.distinct(dependency.c.source_id)).label("evidence_count"),
        )
        .join(
            dependency,
            and_(
                dependency.c.page_id == visible.c.page_id,
                dependency.c.position == visible.c.position,
            ),
        )
        .group_by(visible.c.page_id)
        .subquery()
    )
    first = paragraph.alias("wiki_first")
    matched = paragraph.alias("wiki_matched")
    order = (window.c.updated_at.desc(), window.c.id)
    if sort == "relevance":
        order = (window.c.score.desc(), *order)
    return (
        select(
            totals.c.total,
            window,
            summaries.c.evidence_count,
            first.c.heading.label("first_heading"),
            first.c.plain_text.label("excerpt"),
            matched.c.section_id,
            matched.c.heading,
            matched.c.plain_text.label("match_text"),
        )
        .select_from(totals)
        .outerjoin(window, literal(True))
        .outerjoin(
            summaries,
            summaries.c.page_id == window.c.id,
        )
        .outerjoin(
            first,
            and_(first.c.page_id == window.c.id, first.c.position == summaries.c.first_position),
        )
        .outerjoin(
            matched,
            and_(matched.c.page_id == window.c.id, matched.c.position == window.c.position),
        )
        .order_by(*order)
    )


def _snippet(text, tokens=()):
    spans = []
    for token in tokens:
        word = bytes.fromhex(token[1:]).decode()
        if token.startswith("i"):
            spans.extend(
                match.span()
                for match in IDENTIFIERS.finditer(text)
                if match.group().casefold() == word
            )
        else:
            spans.extend(match.span() for match in re.finditer(re.escape(word), text, re.I))
    start = max(0, min((left for left, _ in spans), default=0) - 45)
    end = min(len(text), start + SNIPPET_LENGTH)
    prefix = "…" if start else ""
    snippet = prefix + text[start:end] + ("…" if end < len(text) else "")
    ranges = []
    for left, right in sorted(set(spans)):
        if start <= left < right <= end:
            low = len(text[start:left].encode("utf-16-le")) // 2 + len(prefix)
            high = len(text[start:right].encode("utf-16-le")) // 2 + len(prefix)
            if ranges and low < ranges[-1][1]:
                ranges[-1][1] = max(ranges[-1][1], high)
            else:
                ranges.append([low, high])
    return snippet, ranges


def list_wiki(
    session: Session,
    *,
    q: str | None,
    sort: str | None,
    cursor: str | None,
    limit: int,
    page_ids: Iterable[str] | None = None,
) -> dict:
    from wiki_app.modules.knowledge.service import title_key

    key = title_key(q or "")
    sort = sort or ("relevance" if key else "updated")
    if sort not in {"relevance", "updated"} or not 1 <= limit <= 100:
        raise AppError("Wiki 列表的排序方式或分页大小无效。")
    scope = sorted(set(page_ids)) if page_ids is not None else None
    binding = _digest([key, sort, scope])
    after = _cursor(cursor, binding) if cursor is not None else None
    postgres = session.get_bind().dialect.name == "postgresql"
    alias = _alias_key(key) if key else None
    tokens = _tokens(key, query=True) if key else []
    identifier_count = sum(token.startswith("i") for token in tokens)
    statement = _listing_statement(bool(key), bool(alias), len(tokens), identifier_count,
                                   scope is not None, postgres, sort, after is not None)
    params = dict(title_key=key, alias_key=alias, scope=scope, window_size=limit + 1)
    params.update((f"term_{index}", f" {token} ") for index, token in enumerate(tokens))
    if postgres and tokens:
        params["fts_query"] = " & ".join(tokens[:identifier_count]) if identifier_count else " | ".join(tokens)
    if after is not None:
        params["after_score"], params["after_updated"], params["after_id"] = after
    results = session.execute(statement, params).all()
    rows = [row for row in results if row.id is not None]
    items = []
    for row in rows[:limit]:
        match = None
        if row.position is not None:
            snippet, highlights = _snippet(row.match_text, tokens)
            if not highlights and row.heading:
                heading_snippet, heading_highlights = _snippet(row.heading, tokens)
                if heading_highlights:
                    snippet, highlights = heading_snippet, heading_highlights
            match = {
                "section_id": row.section_id,
                "heading": row.heading,
                "snippet": snippet,
                "highlights": highlights,
            }
        updated = (
            row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=timezone.utc)
        )
        items.append(
            {
                "id": row.id,
                "title": row.title,
                "updated_at": updated.isoformat(),
                "excerpt": _snippet(row.excerpt)[0] if row.excerpt else None,
                "evidence_count": row.evidence_count or 0,
                "body_status": ("structured" if row.first_heading is not None else "legacy")
                if row.evidence_count
                else "empty",
                "match": match,
            }
        )
    return {
        "items": items,
        "total": results[0].total,
        "next_cursor": _encode_cursor(rows[limit - 1], binding) if len(rows) > limit else None,
    }
