"""按请求发起日计量；日预算、审批和预留共用 PostgreSQL 事务锁。"""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Date, case, cast, func, select, text

from wiki_app.config import get_settings
from wiki_app.errors import AppError, BudgetExceeded
from wiki_app.integrations.resources import BUDGET_LOCK
from wiki_app.models import (
    CaptureInsight,
    ModelCall,
    ProcessingRun,
    Record,
    TokenBudgetAlert,
    TokenBudgetApproval,
    now,
)


def lock(session):
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": BUDGET_LOCK})


def window(current=None):
    current = current or now()
    zone = ZoneInfo(get_settings().usage_timezone)
    day = current.astimezone(zone).date()
    start = datetime.combine(day, time.min, zone).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
    return day, start, end


class DailyBudgetExceeded(BudgetExceeded):
    def __init__(self, next_day):
        super().__init__("今日 Token 额度不足，已暂停新的 LLM 请求；请到设置页审批当天追加额度。")
        self.scheduled_for = next_day


def totals(session, start=None, end=None):
    known = ModelCall.input_tokens.is_not(None) & ModelCall.output_tokens.is_not(None)
    query = select(func.coalesce(func.sum(ModelCall.charged_tokens), 0),
        func.coalesce(func.sum(case((known, ModelCall.charged_tokens), else_=0)), 0))
    if start is not None:
        query = query.where(ModelCall.created_at >= start)
    if end is not None:
        query = query.where(ModelCall.created_at < end)
    used, actual = session.execute(query).one()
    return {"used_tokens": used, "actual_tokens": actual, "estimated_tokens": used - actual}


def status(session, current=None):
    day, start, end = window(current)
    settings = get_settings()
    usage = totals(session, start, end)
    extra = session.scalar(select(func.coalesce(func.sum(TokenBudgetApproval.additional_tokens), 0)).where(
        TokenBudgetApproval.day == day.isoformat(), TokenBudgetApproval.timezone == settings.usage_timezone))
    limit = settings.daily_token_limit + extra
    alert = session.get(TokenBudgetAlert, settings.usage_timezone + ":" + day.isoformat())
    required = alert.required_tokens if alert else 0
    return {**usage, "day": day.isoformat(), "timezone": settings.usage_timezone,
        "base_limit": settings.daily_token_limit, "approved_tokens": extra, "limit": limit,
        "remaining_tokens": max(0, limit - usage["used_tokens"]), "required_tokens": required,
        "blocked": usage["used_tokens"] >= limit or usage["used_tokens"] + required > limit,
        "resets_at": end}


def admit(session, reservation, current):
    """调用方持有预算锁。超额先记录警报，提交后再抛错，避免警报随异常回滚。"""
    if not reservation:
        return True
    value = status(session, current)
    if not value["blocked"] and value["used_tokens"] + reservation <= value["limit"]:
        old_alert = session.get(TokenBudgetAlert, value["timezone"] + ":" + value["day"])
        if old_alert:
            old_alert.required_tokens = 0
        return True
    identifier = value["timezone"] + ":" + value["day"]
    alert = session.get(TokenBudgetAlert, identifier)
    if not alert:
        session.add(TokenBudgetAlert(id=identifier, required_tokens=reservation, triggered_at=current))
    else:
        alert.required_tokens = max(alert.required_tokens, reservation)
        alert.triggered_at = current
    return False


def resume_waiting(session, current=None):
    """仅恢复带次日等待标记的日预算任务，其他失败仍由原有重试入口处理。"""
    runs = list(session.scalars(select(ProcessingRun).where(
        ProcessingRun.status == "budget_exceeded", ProcessingRun.scheduled_for.is_not(None))))
    insights = list(session.scalars(select(CaptureInsight).where(
        CaptureInsight.status == "budget_exceeded", CaptureInsight.scheduled_for.is_not(None))))
    if not runs and not insights:
        return
    lock(session)
    if status(session, current)["blocked"]:
        return
    for item in runs + insights:
        # 与停止/归档统一先锁记录再锁任务，不能用扫描时的旧状态复活已取消任务。
        record = session.scalar(select(Record).where(Record.id == item.record_id).with_for_update(key_share=True))
        session.refresh(item, with_for_update=True)
        if item.status != "budget_exceeded" or item.scheduled_for is None or record.archived or record.version != item.version or record.status == "cancelled":
            continue
        item.status = "queued" if isinstance(item, ProcessingRun) else "pending"
        item.scheduled_for, item.error = None, None
        if isinstance(item, ProcessingRun):
            item.finished_at = None
            record.status = "queued"


def approve(session, data, current=None):
    current = current or now()
    lock(session)
    day, _, _ = window(current)
    settings = get_settings()
    existing = session.get(TokenBudgetApproval, str(data.id))
    if existing:
        if existing.day != data.day.isoformat() or existing.timezone != settings.usage_timezone or existing.additional_tokens != data.additional_tokens or existing.reason != data.reason:
            raise AppError("审批请求已存在且内容不同，请刷新后核对。", "approval_conflict", 409)
        return
    if data.day != day:
        raise AppError("审批日期已过期，请刷新今日额度后重新审批。", "approval_expired", 409)
    session.add(TokenBudgetApproval(id=str(data.id), day=day.isoformat(), timezone=settings.usage_timezone,
        additional_tokens=data.additional_tokens, reason=data.reason, created_at=current))
    session.flush()
    resume_waiting(session, current)


def stage_totals(session, starts, end):
    """同一次请求只计入一个阶段，实际与预留使用额度账本的相同口径。"""
    charged = ModelCall.charged_tokens
    known = ModelCall.input_tokens.is_not(None) & ModelCall.output_tokens.is_not(None)
    stage = case(
        (ModelCall.operation.in_(("test", "embedding")), ModelCall.operation),
        (ModelCall.stage.like("analyze:%"), "analyze"),
        (ModelCall.stage.like("wiki:%"), "wiki"),
        (ModelCall.stage.in_(("analyze", "relate", "wiki", "revisit")), ModelCall.stage),
        else_="other",
    )
    result = {period: {} for period in starts}
    measures = []
    for start in starts.values():
        within = ModelCall.created_at >= start
        measures.extend((func.coalesce(func.sum(charged).filter(within), 0),
            func.coalesce(func.sum(charged).filter(within & known), 0),
            func.count().filter(within)))
    query = select(stage, *measures).where(ModelCall.created_at >= min(starts.values()),
        ModelCall.created_at < end).group_by(stage)
    for name, *values in session.execute(query):
        for index, period in enumerate(starts):
            used, actual, count = values[index * 3:index * 3 + 3]
            if count:
                result[period][name] = {"used_tokens": used, "actual_tokens": actual,
                                        "estimated_tokens": used - actual, "call_count": count}
    return result


def view(session, current=None):
    current = current or now()
    day, _, end = window(current)
    zone = ZoneInfo(get_settings().usage_timezone)
    starts = {"day": day, "week": day - timedelta(days=day.weekday()),
              "month": day.replace(day=1), "year": day.replace(month=1, day=1)}
    starts = {name: datetime.combine(start, time.min, zone).astimezone(timezone.utc)
              for name, start in starts.items()}
    periods = {name: totals(session, start, end) for name, start in starts.items()}
    stages = stage_totals(session, {name: starts[name] for name in ("day", "week", "month")}, end)
    periods["all"] = totals(session)
    daily = status(session, current)
    approvals = list(session.scalars(select(TokenBudgetApproval).order_by(TokenBudgetApproval.created_at.desc()).limit(20)))
    calls = list(session.scalars(select(ModelCall).order_by(ModelCall.created_at.desc()).limit(get_settings().usage_calls_limit)))
    from wiki_app.presentation import columns

    return {"used_tokens": daily["used_tokens"], "limit": daily["limit"],
        "has_estimates": daily["estimated_tokens"] > 0, "daily": daily, "periods": periods, "stages": stages,
        "approvals": [columns(item, "id day timezone additional_tokens reason created_at") for item in approvals],
        "calls": [columns(item, "id run_id stage model status charged_tokens input_tokens output_tokens duration_seconds created_at connection_id revision_id operation receipt") for item in calls]}


def activity(session, current=None):
    """按计费时区聚合当前自然年，固定1月至12月；未来日期仅补空桶。"""
    day, _, end = window(current)
    zone_name = get_settings().usage_timezone
    zone = ZoneInfo(zone_name)
    first = day.replace(month=1, day=1)
    last = day.replace(month=12, day=31)
    start = datetime.combine(first, time.min, zone).astimezone(timezone.utc)
    known = ModelCall.input_tokens.is_not(None) & ModelCall.output_tokens.is_not(None)
    if session.get_bind().dialect.name == "postgresql":
        local_day = cast(func.timezone(zone_name, ModelCall.created_at), Date)
        rows = session.execute(select(local_day, func.sum(ModelCall.charged_tokens),
            func.sum(case((known, ModelCall.charged_tokens), else_=0)), func.count())
            .where(ModelCall.created_at >= start, ModelCall.created_at < end)
            .group_by(local_day)).all()
        buckets = {date.isoformat(): {"used_tokens": used, "actual_tokens": actual,
                   "estimated_tokens": used - actual, "call_count": count}
                   for date, used, actual, count in rows}
    else:
        # 仅无PG的页面CI使用SQLite，Python时区转换保留午夜/DST语义。
        buckets = {}
        rows = session.execute(select(ModelCall.created_at, ModelCall.charged_tokens,
            ModelCall.input_tokens, ModelCall.output_tokens)
            .where(ModelCall.created_at >= start, ModelCall.created_at < end))
        for created, charged, input_tokens, output_tokens in rows:
            date = created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created
            key = date.astimezone(zone).date().isoformat()
            bucket = buckets.setdefault(key, {"used_tokens": 0, "actual_tokens": 0,
                                             "estimated_tokens": 0, "call_count": 0})
            bucket["used_tokens"] += charged
            bucket["actual_tokens" if input_tokens is not None and output_tokens is not None else "estimated_tokens"] += charged
            bucket["call_count"] += 1
    empty = {"used_tokens": 0, "actual_tokens": 0, "estimated_tokens": 0, "call_count": 0}
    days = [{"date": (first + timedelta(days=index)).isoformat(),
             **buckets.get((first + timedelta(days=index)).isoformat(), empty)}
            for index in range((last - first).days + 1)]
    prior = totals(session, end=start)
    prior["call_count"] = session.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.created_at < start))
    return {"start": first.isoformat(), "end": last.isoformat(), "today": day.isoformat(), "timezone": zone_name,
            "days": days, "prior": prior}
