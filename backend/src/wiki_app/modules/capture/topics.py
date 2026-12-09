"""归并已确认的主题名称；资源主题只使用对应来源的证据。"""

from collections import defaultdict

from sqlalchemy import select, update

from wiki_app.errors import AppError
from wiki_app.models import CaptureInput, RecordTopic, Source, Topic
from wiki_app.modules.capture.evidence import input_in_version, source_in_version
from wiki_app.modules.capture.service import insert_once
from wiki_app.modules.capture.topic_aliases import CANONICAL_KEYS, TOPIC_KEYS, TOPIC_NAMES, topic_id
from wiki_app.modules.graph.outbox import request_projection
from wiki_app.modules.knowledge.service import title_key


def validate_topic_evidence(draft, provided: set[str]):
    names = {title_key(name) for name in draft.topics}
    for item in draft.topic_evidence:
        if title_key(item.topic) not in names or any(sid not in provided for sid in item.source_ids):
            raise AppError("主题引用了未提供的来源，结果未保存。", "invalid_evidence", 502)


def sync_topics(session, analysis, *, legacy=False):
    """旧分析没有来源映射时只建记录主题；同版本更新保留人工反馈。"""
    evidence, topics = defaultdict(list), {}
    for item in analysis.topic_evidence:
        key = title_key(item["topic"])
        evidence[CANONICAL_KEYS.get(key, key)].extend(item["source_ids"])
    for name in analysis.topics:
        key = title_key(name)
        key = CANONICAL_KEYS.get(key, key)
        topics.setdefault(key, TOPIC_NAMES[key][0] if key in TOPIC_NAMES else name)
    # 重整可能沿用同一个内容版本。历史反馈保留，当前图谱只展示本次支持的主题。
    session.execute(update(RecordTopic).where(
        RecordTopic.record_id == analysis.record_id, RecordTopic.version == analysis.version,
    ).values(active=False))
    owner = Source.input_id if legacy else input_in_version(analysis.version)
    version_filter = Source.version == analysis.version if legacy else source_in_version(analysis.version)
    for key, name in topics.items():
        insert_once(session, Topic, {"id": topic_id(key), "name": name[:100], "name_key": key}, ["name_key"])
        related = select(Topic.id).where(Topic.name_key.in_(TOPIC_KEYS.get(key, (key,))))
        topic = session.scalar(select(Topic).where(Topic.name_key == key))
        source_ids = list(dict.fromkeys(evidence[key]))
        grouped = defaultdict(list)
        for source_id, input_id in session.execute(select(Source.id, owner).where(
            Source.id.in_(source_ids), Source.record_id == analysis.record_id,
            version_filter,
        )):
            if input_id:
                grouped[input_id].append(source_id)
        scopes = {"record": source_ids, **grouped}
        for scope, ids in scopes.items():
            # 沿用同版本的已有关系，旧别名链接和它的人工反馈继续有效。
            current = list(session.scalars(select(RecordTopic).where(
                RecordTopic.record_id == analysis.record_id, RecordTopic.version == analysis.version,
                RecordTopic.topic_id.in_(related), RecordTopic.scope == scope,
            ).order_by(RecordTopic.feedback == "suggested", RecordTopic.topic_id != topic.id,
                       RecordTopic.id)))
            if current:
                manual = [row for row in current if row.feedback != "suggested"]
                # 旧别名出现互相冲突的人工反馈时，分别保留各自可反馈的关系。
                for row in manual if len({row.feedback for row in manual}) > 1 else current[:1]:
                    row.source_ids, row.active = ids, True
            else:
                prior = select(RecordTopic.version).where(
                    RecordTopic.record_id == analysis.record_id, RecordTopic.topic_id.in_(related),
                    RecordTopic.feedback != "suggested")
                if scope == "record":
                    prior = prior.where(RecordTopic.scope == "record")
                else:
                    item = session.get(CaptureInput, scope)
                    prior = prior.join(CaptureInput, CaptureInput.id == RecordTopic.scope).where(
                        CaptureInput.resource_id == item.resource_id)
                # 同一历史版本的别名反馈可能冲突，只继承一致的选择。
                latest = session.scalar(prior.order_by(RecordTopic.version.desc()).limit(1))
                states = set(session.scalars(prior.with_only_columns(RecordTopic.feedback).where(
                    RecordTopic.version == latest))) if latest is not None else set()
                session.add(RecordTopic(record_id=analysis.record_id, version=analysis.version,
                                        topic_id=topic.id, scope=scope, source_ids=ids,
                                        feedback=states.pop() if len(states) == 1 else "suggested"))
    request_projection(session, "record", analysis.record_id, analysis.version, reason="topics")
