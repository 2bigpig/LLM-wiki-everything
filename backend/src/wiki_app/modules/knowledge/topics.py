"""Wiki 主题从当前证据推断，人工归属和编排独立保存。"""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    String,
    Text,
    and_,
    any_,
    bindparam,
    case,
    delete,
    func,
    literal,
    or_,
    select,
    tuple_,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, mapped_column

from wiki_app.db import Base
from wiki_app.errors import AppError
from wiki_app.models import (
    CaptureInput,
    Record,
    RecordTopic,
    Source,
    Topic,
    WikiPage,
    WikiParagraphDependency,
)
from wiki_app.modules.capture.evidence import input_in_version, source_in_version
from wiki_app.modules.capture.topic_aliases import CANONICAL_KEYS, TOPIC_KEYS, TOPIC_NAMES, topic_id
from wiki_app.modules.knowledge.discovery import (
    pages_sharing_sources,
    visible_page_evidence,
    wiki_link_relations,
)
from wiki_app.modules.knowledge.service import current_sections, title_key

UNCLASSIFIED_TOPIC_ID = "unclassified"
_CANONICAL_IDS = {topic_id(key): key for key in TOPIC_NAMES}
_UNSET = object()
MembershipAction = Literal["include", "exclude"]


class WikiTopicMetadata(Base):
    __tablename__ = "wiki_topic_metadata"

    topic_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    intro: Mapped[str | None] = mapped_column(Text)
    landing_page_id: Mapped[str | None] = mapped_column(ForeignKey("wiki_pages.id", ondelete="SET NULL"))
    questions: Mapped[list] = mapped_column(JSON, default=list)


class WikiTopicMembership(Base):
    __tablename__ = "wiki_topic_memberships"
    __table_args__ = (CheckConstraint("action IN ('include', 'exclude')", name="ck_wiki_topic_membership_action"),)

    topic_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("wiki_pages.id", ondelete="CASCADE"), primary_key=True, index=True)
    action: Mapped[str] = mapped_column(String(7))


WIKI_TOPIC_TABLES = (WikiTopicMetadata, WikiTopicMembership)


@dataclass(frozen=True)
class TopicIdentity:
    id: str
    name: str
    keys: tuple[str, ...]
    aliases: tuple[str, ...] = ()


_UNCLASSIFIED = TopicIdentity(UNCLASSIFIED_TOPIC_ID, "未分类", ())


def _identity(identifier, name, key):
    canonical = CANONICAL_KEYS.get(key)
    if canonical is None:
        return TopicIdentity(identifier, name, (key,))
    canonical_name, *aliases = TOPIC_NAMES[canonical]
    return TopicIdentity(topic_id(canonical), canonical_name, TOPIC_KEYS[canonical], tuple(aliases))


def _require_topic(session, identifier):
    if identifier == UNCLASSIFIED_TOPIC_ID:
        return _UNCLASSIFIED
    if key := _CANONICAL_IDS.get(identifier) or CANONICAL_KEYS.get(title_key(identifier)):
        return _identity(topic_id(key), TOPIC_NAMES[key][0], TOPIC_KEYS[key][0])
    row = session.execute(select(Topic.id, Topic.name, Topic.name_key).where(
        or_(Topic.id == identifier, Topic.name_key == title_key(identifier)),
    ).order_by((Topic.id == identifier).desc()).limit(1)).one_or_none()
    if row is None:
        raise AppError("Wiki 主题不存在。", "not_found", 404)
    return _identity(*row)


def _id_query(session, identifiers):
    if session.get_bind().dialect.name == "postgresql":
        return select(func.unnest(bindparam(None, list(identifiers), type_=ARRAY(String))))
    values = func.json_each(bindparam(None, list(identifiers), type_=JSON)).table_valued("value")
    return select(values.c.value)


def _current_links(topic):
    links = select(
        RecordTopic.record_id, RecordTopic.scope, RecordTopic.topic_id, Topic.name, Topic.name_key,
    ).join(Topic).join(Record, Record.id == RecordTopic.record_id).where(
        RecordTopic.version == Record.version, RecordTopic.active.is_(True), RecordTopic.feedback != "ignored",
        Record.archived.is_(False), Record.deleted_at.is_(None),
    )
    return links.where(Topic.name_key.in_(topic.keys)) if topic else links


def _valid_topic_links(session, links):
    postgres = session.get_bind().dialect.name == "postgresql"
    json_kind = func.json_typeof if postgres else func.json_type
    json_items = func.json_array_elements_text if postgres else func.json_each
    support = json_items(case(
        (json_kind(RecordTopic.source_ids) == "array", RecordTopic.source_ids),
        else_=literal([], type_=JSON),
    )).table_valued("value")
    is_record = RecordTopic.scope == "record"
    live_support = select(Source.id).where(
        Source.id == support.c.value, Source.record_id == RecordTopic.record_id,
        source_in_version(RecordTopic.version),
        or_(is_record, input_in_version(RecordTopic.version) == RecordTopic.scope),
    ).correlate(RecordTopic.__table__, support).exists()
    support_rows = select(support.c.value).correlate(RecordTopic.__table__)
    return links.where(or_(is_record, support_rows.exists()), ~support_rows.where(~live_support).exists())


def _topic_owners(session, links, record_ids, *, whole_library):
    if not record_ids:
        return {}, {}
    postgres = session.get_bind().dialect.name == "postgresql"
    if postgres and whole_library:
        owners = select(Source.record_id).join(WikiParagraphDependency, WikiParagraphDependency.source_id == Source.id)
        links = links.where(RecordTopic.record_id.in_(owners))
    elif postgres:
        links = links.where(RecordTopic.record_id == any_(bindparam(None, list(record_ids), type_=ARRAY(String))))
    else:
        links = links.where(RecordTopic.record_id.in_(_id_query(session, record_ids)))
    valid_links = _valid_topic_links(session, links.add_columns(RecordTopic.version)).cte()
    versions = select(valid_links.c.record_id, valid_links.c.version).distinct().subquery()
    input_ids = (func.array_agg(CaptureInput.id) if postgres
                 else type_coerce(func.json_group_array(CaptureInput.id), JSON))
    inputs = select(CaptureInput.record_id, input_ids.label("input_ids")).join(versions, and_(
        CaptureInput.record_id == versions.c.record_id, CaptureInput.version == versions.c.version,
    )).where(CaptureInput.included.is_(True), CaptureInput.origin != "notes").group_by(CaptureInput.record_id).subquery()
    owners = select(valid_links, inputs.c.input_ids).outerjoin(inputs, inputs.c.record_id == valid_links.c.record_id)
    topics_by_record = defaultdict(list)
    eligible = {}
    identities = {}
    for record_id, link_scope, raw_id, name, key, _, supported_inputs in session.execute(owners):
        if record_id not in record_ids:
            continue
        if raw_id not in identities:
            identities[raw_id] = _identity(raw_id, name, key)
        topics_by_record[record_id].append((link_scope, identities[raw_id]))
        if record_id not in eligible:
            eligible[record_id] = set(supported_inputs or ())
    return topics_by_record, eligible


@dataclass
class _TopicMemberships:
    pages: dict
    topics: dict[str, TopicIdentity]
    inferred: dict[str, dict[str, set[str]]]
    overrides: dict[str, dict[str, MembershipAction]]
    sources: dict[str, set[str]]

    def topic_ids(self, page_id):
        inferred = self.inferred.get(page_id, {})
        override = self.overrides.get(page_id)
        if not override:
            return set(inferred)
        return {identifier for identifier, action in override.items() if action == "include"} | {
            identifier for identifier in inferred if override.get(identifier) != "exclude"
        }


def _topic_candidates(pages, links, overrides):
    records = links.with_only_columns(RecordTopic.record_id)
    linked = select(WikiParagraphDependency.page_id).join(
        Source, Source.id == WikiParagraphDependency.source_id,
    ).where(Source.record_id.in_(records))
    explicit = overrides.with_only_columns(WikiTopicMembership.page_id).where(WikiTopicMembership.action == "include")
    return pages.where(or_(WikiPage.id.in_(linked), WikiPage.id.in_(explicit)))


def _memberships(session, *, topic=None, page_ids=None):
    if page_ids is not None and not page_ids:
        return _TopicMemberships({}, {}, {}, {}, {})
    links = _current_links(topic)
    overrides = select(WikiTopicMembership)
    pages = select(WikiPage.id, WikiPage.title, WikiPage.title_key)
    if page_ids is not None:
        requested = _id_query(session, page_ids)
        pages = pages.where(WikiPage.id.in_(requested))
        overrides = overrides.where(WikiTopicMembership.page_id.in_(requested))
    if topic:
        overrides = overrides.where(WikiTopicMembership.topic_id == topic.id)
        if page_ids is None:
            pages = _topic_candidates(pages, links, overrides)

    scope = pages.with_only_columns(WikiPage.id) if topic or page_ids is not None else None
    pages = {page.id: page for page in session.execute(pages.order_by(WikiPage.updated_at.desc(), WikiPage.id.desc()))}
    visible = defaultdict(set)
    topics = {topic.id: topic} if topic else {}
    inferred = defaultdict(lambda: defaultdict(set))
    evidence = session.execute(visible_page_evidence(scope)).all()
    topics_by_record, eligible = _topic_owners(
        session, links, {row.record_id for row in evidence}, whole_library=scope is None,
    )
    for page_id, source_id, record_id, input_id in evidence:
        visible[page_id].add(source_id)
        inputs = eligible.get(record_id, ())
        for link_scope, identity in topics_by_record.get(record_id, ()):
            if link_scope == "record":
                if len(inputs) == 1 and (input_id is None or input_id in inputs):
                    inferred[page_id][identity.id].add("single_input_record")
                if pages[page_id].title_key in identity.keys:
                    inferred[page_id][identity.id].add("exact_title")
            elif input_id == link_scope and input_id in inputs:
                inferred[page_id][identity.id].add("input")
            topics[identity.id] = identity
    readable = {page_id: page for page_id, page in pages.items() if page_id in visible}
    overrides_by_page = defaultdict(dict)
    editable_pages = pages if page_ids is not None and not topic else readable
    for row in session.scalars(overrides):
        if row.page_id in editable_pages:
            overrides_by_page[row.page_id][row.topic_id] = row.action
    if not topic:
        custom_ids = {identifier for choices in overrides_by_page.values() for identifier in choices}
        for identifier in custom_ids & _CANONICAL_IDS.keys():
            key = _CANONICAL_IDS[identifier]
            topics[identifier] = _identity(identifier, TOPIC_NAMES[key][0], TOPIC_KEYS[key][0])
        custom_ids -= topics.keys()
        if custom_ids:
            for row in session.execute(select(Topic.id, Topic.name, Topic.name_key).where(
                Topic.id.in_(_id_query(session, custom_ids)),
            )):
                identity = _identity(*row)
                topics[identity.id] = identity

    return _TopicMemberships(readable, topics, inferred, overrides_by_page, visible)


def _excerpt(page, active):
    if page.sections is None:
        text = next((line.strip() for line in page.generated.splitlines()
                     if line.strip() and not line.lstrip().startswith("#")), "")
    else:
        sections = current_sections(page, active)
        text = sections[0]["content"].strip() if sections else ""
    sentence = re.match(r"^.{1,179}?(?:[。！？!?]|\.(?=\s|$))", " ".join(text.split()))
    return sentence[0] if sentence else None


def _summary(topic, count, metadata=None, excerpt=None):
    return {"id": topic.id, "name": topic.name, "aliases": list(topic.aliases), "page_count": count,
            "unclassified": topic == _UNCLASSIFIED, "intro": metadata.intro if metadata else None,
            "excerpt": excerpt}


def list_wiki_topics(session):
    """Return a finite summary per current group and a separate unclassified group."""
    memberships = _memberships(session)
    groups = defaultdict(list)
    for page_id, page in memberships.pages.items():
        for identifier in memberships.topic_ids(page_id) or (UNCLASSIFIED_TOPIC_ID,):
            groups[identifier].append(page)
    metadata = {row.topic_id: row for row in session.scalars(select(WikiTopicMetadata).where(
        WikiTopicMetadata.topic_id.in_(_id_query(session, groups)),
    ))}
    representatives = {pages[0].id for pages in groups.values()}
    excerpts = {row.id: _excerpt(row, memberships.sources[row.id]) for row in session.execute(
        select(WikiPage.id, WikiPage.sections, WikiPage.generated).where(
            WikiPage.id.in_(_id_query(session, representatives)),
        ),
    )} if representatives else {}

    def summary(topic, pages):
        return _summary(topic, len(pages), metadata.get(topic.id), excerpts[pages[0].id])

    items = [summary(memberships.topics[identifier], pages) for identifier, pages in groups.items()
             if identifier != UNCLASSIFIED_TOPIC_ID]
    items.sort(key=lambda item: (-item["page_count"], title_key(item["name"]), item["id"]))
    unclassified = groups[UNCLASSIFIED_TOPIC_ID]
    return {"items": items, "unclassified": summary(_UNCLASSIFIED, unclassified) if unclassified else _summary(_UNCLASSIFIED, 0),
            "readable_page_count": len(memberships.pages)}


def _topic_pages(session, topic, page_ids=None):
    memberships = _memberships(session, topic=None if topic == _UNCLASSIFIED else topic, page_ids=page_ids)
    pages = {page_id: page for page_id, page in memberships.pages.items()
             if (not memberships.topic_ids(page_id) if topic == _UNCLASSIFIED else
                 topic.id in memberships.topic_ids(page_id))}
    return pages, memberships.sources


def wiki_topic_page_ids(session, identifier, *, page_ids=None):
    """Return the readable membership set for the topic, optionally intersected with candidates."""
    pages, _ = _topic_pages(session, _require_topic(session, identifier), page_ids)
    return set(pages)


def get_wiki_topic(session, identifier):
    topic = _require_topic(session, identifier)
    pages, sources = _topic_pages(session, topic)
    metadata = session.get(WikiTopicMetadata, topic.id) if topic != _UNCLASSIFIED else None
    landing = metadata.landing_page_id if metadata and metadata.landing_page_id in pages else None
    questions = []
    for entry in metadata.questions if metadata else []:
        targets = [page_id for page_id in entry["page_ids"] if page_id in pages]
        if targets:
            questions.append({"question": entry["question"], "page_ids": targets})
    representative = landing or next(iter(pages), None)
    excerpt = None
    if representative is not None:
        body = session.execute(select(WikiPage.sections, WikiPage.generated).where(WikiPage.id == representative)).one()
        excerpt = _excerpt(body, sources[representative])
    return {**_summary(topic, len(pages), metadata, excerpt),
            "landing_page_id": landing, "questions": questions,
            "entry_titles": {page_id: pages[page_id].title for page_id in
                             ({landing} | {pid for row in questions for pid in row["page_ids"]}) if page_id in pages},
            "curation": {"intro": metadata.intro, "landing_page_id": metadata.landing_page_id,
                         "questions": metadata.questions} if metadata else None}


def get_wiki_page_topics(session, page_id):
    """Describe inferred and explicit choices for editing a page's current assignments."""
    if session.get(WikiPage, page_id) is None:
        raise AppError("Wiki 页面不存在。", "not_found", 404)
    memberships = _memberships(session, page_ids={page_id})
    inferred = memberships.inferred.get(page_id, {})
    overrides = memberships.overrides.get(page_id, {})
    included = memberships.topic_ids(page_id) if page_id in memberships.pages else set()
    items = []
    for identifier in inferred.keys() | overrides.keys():
        identity = memberships.topics[identifier]
        items.append({"id": identifier, "name": identity.name, "included": identifier in included,
                      "action": overrides.get(identifier), "reasons": sorted(inferred.get(identifier, ()))})
    items.sort(key=lambda item: (title_key(item["name"]), item["id"]))
    choices = {}
    for row in session.execute(select(Topic.id, Topic.name, Topic.name_key)):
        identity = _identity(*row)
        choices[identity.id] = {"id": identity.id, "name": identity.name}
    for identity in memberships.topics.values():
        choices[identity.id] = {"id": identity.id, "name": identity.name}
    return {"items": items, "unclassified": page_id in memberships.pages and not included,
            "choices": sorted(choices.values(), key=lambda item: (title_key(item["name"]), item["id"]))}


def _recent_topic_matches(session, topic, excluded, limit):
    if limit <= 0:
        return []
    overrides = select(WikiTopicMembership).where(WikiTopicMembership.topic_id == topic.id)
    batch_size = max(32, limit)
    candidates = _topic_candidates(select(WikiPage.id, WikiPage.updated_at), _current_links(topic), overrides)
    candidates = candidates.where(WikiPage.id.not_in(_id_query(session, excluded))).order_by(
        WikiPage.updated_at.desc(), WikiPage.id.desc(),
    ).limit(batch_size)
    batch = candidates
    matched = []
    while rows := session.execute(batch).all():
        pages, _ = _topic_pages(session, topic, {row.id for row in rows})
        matched.extend(row.id for row in rows if row.id in pages)
        if len(matched) >= limit or len(rows) < batch_size:
            break
        last = rows[-1]
        batch = candidates.where(tuple_(WikiPage.updated_at, WikiPage.id) < (last.updated_at, last.id))
    return matched[:limit]


def related_wiki_pages(session, page_id, *, limit=8):
    memberships = _memberships(session, page_ids={page_id})
    if page_id not in memberships.pages:
        return []
    reasons = defaultdict(list)
    for identifier, kind in sorted(wiki_link_relations(session, page_id), key=lambda row: row[1], reverse=True):
        reasons[identifier].append({"kind": kind})
    linked = set(reasons)
    source_ids = memberships.sources[page_id]
    shared = set(pages_sharing_sources(session, _id_query(session, source_ids))) - {page_id}
    for identifier in shared:
        reasons[identifier].append({"kind": "source"})
    preferred = linked | shared
    topics = sorted((memberships.topics[identifier] for identifier in memberships.topic_ids(page_id)),
                    key=lambda topic: (title_key(topic.name), topic.id))
    for topic in topics:
        if len(topics) == 1:
            pages, _ = _topic_pages(session, topic, preferred)
            matches = [*pages, *_recent_topic_matches(session, topic, preferred | {page_id}, limit - len(preferred))]
        else:
            pages, _ = _topic_pages(session, topic)
            matches = pages.keys() - {page_id}
        for identifier in matches:
            reasons[identifier].append({"kind": "topic", "name": topic.name})
    if not reasons:
        return []
    recent = list(session.execute(select(WikiPage.id, WikiPage.title).where(
        WikiPage.id.in_(_id_query(session, reasons)),
    ).order_by(WikiPage.updated_at.desc(), WikiPage.id.desc())))
    recent.sort(key=lambda row: (row.id not in linked, row.id not in shared, -len(reasons[row.id])))
    return [{"id": row.id, "title": row.title, "reasons": reasons[row.id]} for row in recent[:limit]]


def _editable_topic(session, identifier):
    topic = _require_topic(session, identifier)
    if topic == _UNCLASSIFIED:
        raise AppError("未分类由当前主题归属决定。")
    return topic


def _upsert(session, model, values, keys, changes):
    insert = postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(model).values(**values)
    session.execute(statement.on_conflict_do_update(index_elements=keys, set_=changes))


def update_wiki_topic(session, identifier, *, intro=_UNSET, landing_page_id=_UNSET, questions=_UNSET):
    """Patch curation fields. Use null to clear intro/landing and an empty list to clear questions."""
    topic = _editable_topic(session, identifier)
    changes = {}
    targets = set()
    if intro is not _UNSET:
        if intro is not None and (not isinstance(intro, str) or len(intro) > 4000):
            raise AppError("主题导读无效。")
        changes["intro"] = intro.strip() or None if intro is not None else None
    if landing_page_id is not _UNSET:
        if landing_page_id is not None:
            if not isinstance(landing_page_id, str) or not landing_page_id or len(landing_page_id) > 36:
                raise AppError("主题入口页无效。")
            targets.add(landing_page_id)
        changes["landing_page_id"] = landing_page_id
    if questions is not _UNSET:
        if not isinstance(questions, list) or len(questions) > 20:
            raise AppError("主题问题无效。")
        entries = []
        for entry in questions:
            question = entry.get("question") if isinstance(entry, dict) else None
            page_ids = entry.get("page_ids") if isinstance(entry, dict) else None
            if (not isinstance(question, str) or not question.strip() or len(question) > 240
                    or not isinstance(page_ids, list) or not 1 <= len(page_ids) <= 20
                    or any(not isinstance(page_id, str) or not page_id or len(page_id) > 36 for page_id in page_ids)):
                raise AppError("主题问题或目标页面无效。")
            targets.update(page_ids)
            entries.append({"question": question.strip(), "page_ids": list(dict.fromkeys(page_ids))})
        changes["questions"] = entries
    if targets and set(session.scalars(select(WikiPage.id).where(WikiPage.id.in_(_id_query(session, targets))))) != targets:
        raise AppError("Wiki 页面不存在。", "not_found", 404)
    if changes:
        _upsert(session, WikiTopicMetadata, {"topic_id": topic.id, **changes}, ["topic_id"], changes)
        existing = session.identity_map.get(session.identity_key(WikiTopicMetadata, topic.id))
        if existing is not None:
            session.expire(existing)
    return get_wiki_topic(session, topic.id)


def set_wiki_topic_membership(session, identifier, page_id, action: MembershipAction | None):
    """Save or clear one canonical override. The caller owns the transaction."""
    topic = _editable_topic(session, identifier)
    if session.get(WikiPage, page_id) is None:
        raise AppError("Wiki 页面不存在。", "not_found", 404)
    if action not in (None, "include", "exclude"):
        raise AppError("Wiki 主题归属操作无效。")
    if action is None:
        session.execute(delete(WikiTopicMembership).where(
            WikiTopicMembership.topic_id == topic.id, WikiTopicMembership.page_id == page_id,
        ))
    else:
        _upsert(session, WikiTopicMembership, {"topic_id": topic.id, "page_id": page_id, "action": action},
                ["topic_id", "page_id"], {"action": action})
        existing = session.identity_map.get(session.identity_key(WikiTopicMembership, (topic.id, page_id)))
        if existing is not None:
            session.expire(existing)
    return {"topic_id": topic.id, "page_id": page_id, "action": action}
