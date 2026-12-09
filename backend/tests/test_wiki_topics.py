from datetime import datetime, timezone

import pytest
from sqlalchemy import event

from wiki_app import db
from wiki_app.errors import AppError
from wiki_app.models import (
    CaptureInput,
    Record,
    RecordSourceUse,
    RecordTopic,
    Resource,
    Source,
    Topic,
    WikiPage,
)
from wiki_app.modules.capture.topic_aliases import topic_id
from wiki_app.modules.knowledge.discovery import sync_page_index
from wiki_app.modules.knowledge.service import title_key
from wiki_app.modules.knowledge.topics import (
    UNCLASSIFIED_TOPIC_ID,
    get_wiki_page_topics,
    get_wiki_topic,
    list_wiki_topics,
    set_wiki_topic_membership,
    update_wiki_topic,
    wiki_topic_page_ids,
)


def add(session, model, **values):
    row = model(**values)
    session.add(row)
    session.flush()
    return row


def record(session, title, *, version=1):
    return add(session, Record, kind="text", title=title, version=version)


def input_row(session, record, origin, *, version=None):
    resource = add(session, Resource, kind="text", identity=f"{record.id}:{origin}", label=origin)
    return add(session, CaptureInput, record_id=record.id, version=version or record.version,
               resource_id=resource.id, origin=origin, kind="text", label=origin, position=0, included=True)


def source(session, record, input_row, *, ordinal=0):
    return add(session, Source, record_id=record.id, input_id=input_row.id, version=input_row.version,
               origin=input_row.origin, ordinal=ordinal, text="证据。", method="text")


def topic(session, name):
    return add(session, Topic, name=name, name_key=title_key(name))


def link(session, record, topic, *, scope="record", citations=(), **values):
    return add(session, RecordTopic, record_id=record.id, version=values.pop("version", record.version),
               topic_id=topic.id, scope=scope, source_ids=[source.id for source in citations], **values)


def page(session, title, *paragraphs):
    sections = [{"heading": "导读", "content": text, "source_ids": [source.id for source in sources]}
                for text, sources in paragraphs]
    result = add(session, WikiPage, title=title, title_key=title_key(title), sections=sections,
                 source_ids=list(dict.fromkeys(source_id for section in sections for source_id in section["source_ids"])))
    sync_page_index(session, result)
    return result


def test_inference_uses_canonical_aliases_and_current_input_ownership(environment):
    canonical_id = topic_id("检索增强生成")
    with db.transaction() as session:
        rag = topic(session, "RAG")
        chinese = topic(session, "检索增强生成")
        ignored = topic(session, "忽略主题")
        historical = topic(session, "历史主题")
        mixed = record(session, "混合收藏", version=2)
        prior = input_row(session, mixed, "prior", version=1)
        reuse = input_row(session, mixed, "reuse")
        other = input_row(session, mixed, "other")
        reused_source = source(session, mixed, prior)
        other_source = source(session, mixed, other)
        add(session, RecordSourceUse, source_id=reused_source.id, version=mixed.version, input_id=reuse.id)
        link(session, mixed, rag, scope=reuse.id, citations=[reused_source])
        link(session, mixed, chinese, scope=reuse.id, citations=[reused_source])
        link(session, mixed, rag)
        link(session, mixed, ignored, citations=[reused_source], scope=reuse.id, feedback="ignored")
        link(session, mixed, historical, version=1)
        reused = page(session, "重排序", ("重排序发生在检索之后。", [reused_source, reused_source]))
        wrong_input = page(session, "另一个概念", ("这篇只引用第二个输入。", [other_source]))
        exact = page(session, "Retrieval-Augmented Generation", ("标题是受控别名。", [other_source]))
        single = record(session, "单输入收藏")
        only = input_row(session, single, "text")
        input_row(session, single, "notes")
        input_row(session, single, "excluded").included = False
        single_source = source(session, single, only)
        link(session, single, rag)
        legacy = add(session, WikiPage, title="旧版页面", title_key="旧版页面", source_ids=[single_source.id],
                     sections=None, generated="旧版内容也依赖有效证据。")
        sync_page_index(session, legacy)
        page(session, "仅标题可用")

        groups = list_wiki_topics(session)
        assert [(item["id"], item["page_count"]) for item in groups["items"]] == [(canonical_id, 3)]
        assert groups["unclassified"]["page_count"] == 1
        assert groups["readable_page_count"] == 4
        assert get_wiki_topic(session, rag.id)["id"] == canonical_id
        assert wiki_topic_page_ids(session, "RAG") == {reused.id, exact.id, legacy.id}
        assert wiki_topic_page_ids(session, canonical_id, page_ids={reused.id, wrong_input.id}) == {reused.id}
        assert wiki_topic_page_ids(session, UNCLASSIFIED_TOPIC_ID) == {wrong_input.id}
        assert get_wiki_page_topics(session, reused.id)["items"][0]["reasons"] == ["input"]
        assert get_wiki_page_topics(session, exact.id)["items"][0]["reasons"] == ["exact_title"]
        assert get_wiki_page_topics(session, legacy.id)["items"][0]["reasons"] == ["single_input_record"]


def test_mixed_paragraph_withdrawal_recomputes_counts_and_preserves_curation(environment):
    with db.transaction() as session:
        rag = topic(session, "RAG")
        removal = record(session, "待归档")
        retained = record(session, "保留")
        incomplete = source(session, removal, input_row(session, removal, "text"))
        mixed_support = source(session, retained, input_row(session, retained, "rag"))
        independent = source(session, retained, input_row(session, retained, "unrelated"))
        link(session, retained, rag, scope=mixed_support.input_id, citations=[mixed_support])
        mixed = page(session, "混合证据", ("混合段落。", [incomplete, mixed_support]),
                     ("独立段落。", [independent]))
        excluded = page(session, "排除页", ("可读证据。", [mixed_support]))
        manual = page(session, "手选入口", ("入口摘录。", [independent]))
        title_only = page(session, "等待找回证据", ("暂不可见。", [incomplete]))
        canonical_id = topic_id("检索增强生成")
        set_wiki_topic_membership(session, rag.id, excluded.id, "exclude")
        set_wiki_topic_membership(session, rag.id, manual.id, "include")
        set_wiki_topic_membership(session, rag.id, title_only.id, "include")
        curated = update_wiki_topic(session, rag.id, intro="怎样理解检索？", landing_page_id=manual.id,
                                    questions=[{"question": "去哪里读？", "page_ids": [mixed.id, manual.id]}])
        assert curated["page_count"] == 3
        assert curated["landing_page_id"] == manual.id
        assert curated["excerpt"] == "入口摘录。"
        assert curated["questions"][0]["page_ids"] == [mixed.id, manual.id]

        removal.archived = True
        assert wiki_topic_page_ids(session, canonical_id) == {manual.id}
        assert wiki_topic_page_ids(session, UNCLASSIFIED_TOPIC_ID) == {mixed.id, excluded.id}
        assert list_wiki_topics(session)["items"][0]["page_count"] == 1
        assert get_wiki_page_topics(session, title_only.id)["items"][0]["action"] == "include"
        detail = get_wiki_topic(session, rag.id)
        assert detail["questions"][0]["page_ids"] == [manual.id]
        assert detail["curation"]["questions"][0]["page_ids"] == [mixed.id, manual.id]

        set_wiki_topic_membership(session, canonical_id, excluded.id, None)
        set_wiki_topic_membership(session, canonical_id, manual.id, None)
        detail = get_wiki_topic(session, canonical_id)
        assert wiki_topic_page_ids(session, canonical_id) == {excluded.id}
        assert detail["landing_page_id"] is None
        assert detail["curation"]["landing_page_id"] == manual.id
        assert update_wiki_topic(session, canonical_id, intro=None)["curation"]["landing_page_id"] == manual.id
        detail = update_wiki_topic(session, canonical_id, landing_page_id=None, questions=[])
        assert detail["curation"] == {"intro": None, "landing_page_id": None, "questions": []}


def test_related_pages_explain_distinct_live_reasons(client):
    with db.transaction() as session:
        group = topic(session, "复盘")
        first = record(session, "原件一")
        second = record(session, "原件二")
        shared = source(session, first, input_row(session, first, "text"))
        withdrawn = source(session, second, input_row(session, second, "text"))
        current = page(session, "当前条目", ("当前结论。", [shared]))
        sibling = page(session, "共享来源", ("共享证据。", [shared, withdrawn]))
        for item in (current, sibling):
            set_wiki_topic_membership(session, group.id, item.id, "include")
        page_id, sibling_id, owner_id = current.id, sibling.id, second.id
    path = f"/api/wiki/{page_id}/related"
    assert client.get(path).json() == {"items": [{"id": sibling_id, "title": "共享来源", "reasons": [
        {"kind": "source"}, {"kind": "topic", "name": "复盘"},
    ]}]}
    with db.transaction() as session:
        session.get(Record, owner_id).archived = True
    assert client.get(path).json() == {"items": []}


def test_related_indexes_rendered_links_and_checks_both_ends_for_live_evidence(client):
    with db.transaction() as session:
        main_owner = record(session, "本文原件")
        linked_owner = record(session, "双向原件")
        other_owner = record(session, "其他原件")
        withdrawn_owner = record(session, "待撤下原件")
        main = source(session, main_owner, input_row(session, main_owner, "text"))
        linked = source(session, linked_owner, input_row(session, linked_owner, "text"))
        other = source(session, other_owner, input_row(session, other_owner, "text"))
        withdrawn = source(session, withdrawn_owner, input_row(session, withdrawn_owner, "text"))
        current = page(session, "当前条目", ("可读正文。", [main]))
        both = page(session, "双向条目", (f"[当前条目](/wiki/{current.id})", [linked]))
        code_only = page(session, "代码内目标", ("可读正文。", [other]))
        hidden = page(session, "撤下后只剩标题", ("可读正文。", [withdrawn]))
        reference = add(session, WikiPage, title="旧版反向条目", title_key="旧版反向条目", sections=None,
                        generated=f"## [当前条目][entry]\n\n[entry]: /wiki/{current.id}#section-start",
                        source_ids=[other.id])
        sync_page_index(session, reference)
        current.sections = [
            {**current.sections[0], "content": (
                f"[双向条目](/wiki/./{both.id}#section-start) [再次链接](/%77iki/{both.id}/?view=read)\n\n"
                f"[编码路径分隔符](/wiki%2F{code_only.id}) [编码尾部分隔符](/wiki/{code_only.id}%2F)\n\n"
                f"`[行内代码](/wiki/{code_only.id})`\n\n```md\n[围栏代码](/wiki/{code_only.id})\n```\n\n"
                f"\\[转义](/wiki/{code_only.id}) <a href='/wiki/{code_only.id}'>原始 HTML</a>\n\n"
                f"[外部同路径](https://example.invalid/wiki/{code_only.id}) [自己](/wiki/{current.id})\n\n"
                f"[段落外定义][across] [可见段落指向已撤下目标](/wiki/{hidden.id})"
            )},
            {"heading": "附录", "content": f"[across]: /wiki/{code_only.id}", "source_ids": [main.id]},
            {"heading": "附录", "content": f"[撤下段落内链接](/wiki/{code_only.id})", "source_ids": [withdrawn.id]},
        ]
        current.source_ids = [main.id, withdrawn.id]
        sync_page_index(session, current)
        for name in ("主题甲", "主题乙"):
            group = topic(session, name)
            for entry in (current, both):
                set_wiki_topic_membership(session, group.id, entry.id, "include")
        withdrawn_owner.archived = True
        current_id, both_id, reference_id, linked_owner_id = current.id, both.id, reference.id, linked_owner.id

    endpoint = f"/api/wiki/{current_id}/related"
    assert [(item["id"], item["reasons"]) for item in client.get(endpoint).json()["items"]] == [
        (both_id, [{"kind": "outgoing"}, {"kind": "incoming"},
                   {"kind": "topic", "name": "主题乙"}, {"kind": "topic", "name": "主题甲"}]),
        (reference_id, [{"kind": "incoming"}]),
    ]
    with db.transaction() as session:
        session.get(Record, linked_owner_id).archived = True
    assert [item["id"] for item in client.get(endpoint).json()["items"]] == [reference_id]

    with db.transaction() as session:
        legacy = session.get(WikiPage, reference_id)
        legacy.generated = "更新后不再包含链接。"
        sync_page_index(session, legacy)
    assert client.get(endpoint).json() == {"items": []}


def test_related_skips_withdrawn_topic_candidates_across_equal_timestamps(client):
    with db.transaction() as session:
        group = topic(session, "复盘")
        active = record(session, "原件")
        retired = record(session, "撤下的原件")
        original = source(session, active, input_row(session, active, "text"))
        independent = source(session, active, input_row(session, active, "another"))
        withdrawn = source(session, retired, input_row(session, retired, "text"))
        current = page(session, "当前条目", ("当前结论。", [original]))
        other = page(session, "共享主题", ("同主题。", [independent]))
        shared = page(session, "共享来源", ("同来源。", [original]))
        for item in (current, other, shared):
            set_wiki_topic_membership(session, group.id, item.id, "include")
            item.updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
        stamp = datetime(2025, 1, 1, tzinfo=timezone.utc)
        for index in range(35):
            candidate = page(session, f"已撤下 {index}", ("已经撤下。", [withdrawn]))
            candidate.updated_at = stamp
            set_wiki_topic_membership(session, group.id, candidate.id, "include")
        retired.archived = True
        page_id, shared_id, other_id = current.id, shared.id, other.id

    items = client.get(f"/api/wiki/{page_id}/related").json()["items"]
    assert [(item["id"], item["reasons"]) for item in items] == [
        (shared_id, [{"kind": "source"}, {"kind": "topic", "name": "复盘"}]),
        (other_id, [{"kind": "topic", "name": "复盘"}]),
    ]


def test_empty_library_and_unclassified_group_are_browsable(environment):
    with db.read_snapshot() as session:
        groups = list_wiki_topics(session)
        assert groups["items"] == []
        assert groups["readable_page_count"] == 0
        assert get_wiki_topic(session, UNCLASSIFIED_TOPIC_ID)["page_count"] == 0
        with pytest.raises(AppError) as error:
            get_wiki_topic(session, "missing-topic")
        assert error.value.status == 404


def test_topic_list_batches_queries_across_cards(environment):
    def seed(session, index):
        name = f"主题 {index:02d}"
        owner = record(session, name)
        citation = source(session, owner, input_row(session, owner, "text"))
        group = topic(session, name)
        link(session, owner, group, citations=[citation])
        page(session, f"页面 {index:02d}", ("可阅读的证据。", [citation]))

    def measure():
        queries = []

        def capture(_connection, _cursor, statement, *_):
            if statement.lstrip().upper().startswith("SELECT"):
                queries.append(statement)

        event.listen(db.engine, "before_cursor_execute", capture)
        try:
            with db.read_snapshot() as session:
                return list_wiki_topics(session), len(queries)
        finally:
            event.remove(db.engine, "before_cursor_execute", capture)

    with db.transaction() as session:
        seed(session, 0)
    single, single_queries = measure()
    assert len(single["items"]) == 1
    with db.transaction() as session:
        for index in range(1, 25):
            seed(session, index)
    many, many_queries = measure()
    assert [item["name"] for item in many["items"]] == [f"主题 {index:02d}" for index in range(25)]
    assert many_queries == single_queries
