from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from wiki_app import db
from wiki_app.errors import AppError
from wiki_app.models import Record, WikiPage, WikiRepair
from wiki_app.modules.capture.evidence import active_source_ids
from wiki_app.modules.library import trash
from wiki_app.modules.library.service import get_record

router = APIRouter(tags=["回收站"])


class Removal(BaseModel):
    version: int = Field(ge=1)
    incorrect: bool = False


@router.get("/trash")
def list_trash(offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
    with db.SessionLocal() as session:
        query = select(Record).where(Record.deleted_at.is_not(None))
        items = session.scalars(query.order_by(Record.deleted_at.desc(), Record.id).offset(offset).limit(limit))
        return {"items": [{"id": r.id, "title": r.title, "deleted_at": r.deleted_at,
                           "version": r.edit_version} for r in items],
                "total": session.scalar(select(func.count()).select_from(query.subquery()))}


@router.get("/records/{record_id}/delete-impact")
def deletion_impact(record_id: str):
    with db.SessionLocal() as session:
        return trash.impact(session, get_record(session, record_id))


@router.post("/records/{record_id}/trash")
def move_to_trash(record_id: str, body: Removal):
    with db.transaction() as session:
        trash.move(session, record_id, body.version, body.incorrect)
    return {"deleted": True}


@router.post("/trash/{record_id}/restore")
def restore_record(record_id: str):
    with db.transaction() as session:
        trash.restore(session, record_id)
    return {"restored": True}


@router.delete("/trash/{record_id}")
def purge_record(record_id: str, version: int = Query(ge=1)):
    with db.transaction() as session:
        trash.purge(session, record_id, version)
    return {"purged": True}


@router.post("/wiki/{page_id}/repair")
def repair_page(page_id: str):
    with db.transaction() as session:
        page = session.get(WikiPage, page_id, with_for_update=True)
        if not page:
            raise AppError("Wiki 页面不存在。", "not_found", 404)
        active = active_source_ids(session, page.source_ids)
        if active == set(page.source_ids):
            raise AppError("页面引用已经有效，请刷新。", "current", 409)
        job = session.get(WikiRepair, page_id, with_for_update=True)
        if not active:
            raise AppError("没有可复核的有效来源。请先更新收藏知识或恢复来源。", "no_evidence", 409)
        if not job or job.status not in ("queued", "waiting_schedule", "budget_exceeded"):
            job = trash.queue_repair(session, page, True)
        return {"status": job.status}
