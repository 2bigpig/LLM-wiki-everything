"""图谱查询和建议反馈；鉴权由公共 API 路由统一应用。"""

from datetime import datetime, timezone

from fastapi import APIRouter, Query
from pydantic import Field
from sqlalchemy import select

from wiki_app import db
from wiki_app.errors import AppError
from wiki_app.models import Record, RecordTopic, Topic
from wiki_app.modules.capture.topic_aliases import CANONICAL_KEYS, TOPIC_KEYS
from wiki_app.modules.graph.outbox import request_projection
from wiki_app.modules.graph.service import graph_data, node_detail, valid_evidence
from wiki_app.schemas import InsightFeedback

router = APIRouter(tags=["知识图谱"])


class TopicFeedback(InsightFeedback):
    reference_ids: list[str] = Field(default_factory=list, max_length=32)


@router.get("/graph")
def graph(focus: str | None = None, q: str = Query(default="", max_length=200),
          hops: int | None = None, kinds: str = "", since: datetime | None = None,
          until: datetime | None = None, include_archived: bool = False):
    # 无时区的 API 日期按 UTC 处理，避免混合日期输入比较时抛出内部错误。
    since = since.replace(tzinfo=timezone.utc) if since and since.tzinfo is None else since
    until = until.replace(tzinfo=timezone.utc) if until and until.tzinfo is None else until
    if since and until and since > until:
        raise AppError("开始时间不能晚于结束时间。")
    with db.read_snapshot() as session:
        return graph_data(session, focus=focus, q=q, hops=hops,
                          kinds=kinds.split(",") if kinds else None,
                          since=since, until=until, include_archived=include_archived)


@router.get("/graph/nodes/{kind}/{identifier}")
def detail(kind: str, identifier: str, include_archived: bool = False):
    with db.read_snapshot() as session:
        return node_detail(session, kind + ":" + identifier, include_archived)


@router.patch("/graph/topics/{link_id}")
def topic_feedback(link_id: str, data: TopicFeedback):
    with db.transaction() as session:
        link = session.get(RecordTopic, link_id)
        if not link:
            raise AppError("主题关系不存在。", "not_found", 404)
        record = session.get(Record, link.record_id, with_for_update=True)
        if not record:
            raise AppError("关系来源已经更新，请刷新后核对。", "version_conflict", 409)
        session.refresh(link)
        if record.version != link.version or record.archived or record.deleted_at or not link.active:
            raise AppError("关系来源已经更新，请刷新后核对。", "version_conflict", 409)
        if link.source_ids and not valid_evidence(session, [{"source_id": sid} for sid in link.source_ids]):
            raise AppError("关系证据已经失效。", "version_conflict", 409)
        links = [link]
        requested = set(data.reference_ids) | {link_id}
        if len(requested) > 1:
            # 变更要求整组匹配。已生效的重试允许匹配扩大后的组中的原成员。
            name_key = session.get(Topic, link.topic_id).name_key
            key = CANONICAL_KEYS.get(name_key, name_key)
            candidates = session.scalars(select(RecordTopic).join(Topic).where(
                RecordTopic.record_id == link.record_id, RecordTopic.version == link.version,
                RecordTopic.scope == link.scope, RecordTopic.active.is_(True), RecordTopic.feedback == link.feedback,
                Topic.name_key.in_(TOPIC_KEYS.get(key, (key,))),
            ))
            links = [candidate for candidate in candidates if set(candidate.source_ids) == set(link.source_ids)]
            matching = {candidate.id for candidate in links}
            valid = requested <= matching if link.feedback == data.feedback else requested == matching
            if not valid:
                raise AppError("主题关系已经变化，请刷新后核对。", "version_conflict", 409)
        if link.feedback != data.feedback:
            for candidate in links:
                candidate.feedback = data.feedback
            # 反馈会改变图谱呈现，更新收藏时间戳供公共状态检查发现修订。
            record.updated_at = datetime.now(timezone.utc)
            request_projection(session, "record", record.id, record.version, reason="topic_feedback")
        return {"id": link.id, "feedback": link.feedback}
