"""日预算与审批在随机 PostgreSQL schema 验收，不调用云模型或改动用户资料。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_capture_postgres import native as native
from test_model_management import add_model

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.main import app
from wiki_app.models import ModelCall, ProcessingRun, TokenBudgetApproval
from wiki_app.modules.model_management import budget, calls, scheduling, service
from wiki_app.modules.processing import graph


@pytest.fixture
def daily(native, monkeypatch, configure):
    engine, config = native
    with engine.begin() as connection:
        connection = connection.execution_options(schema_translate_map={None: config.attributes["version_table_schema"]})
        db.Base.metadata.create_all(connection)
    configure(llm={"daily_token_limit": 100, "usage_timezone": "Asia/Shanghai"})
    monkeypatch.setenv("MODEL_CREDENTIAL_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    clock = [datetime(2026, 11, 22, 4, tzinfo=timezone.utc)]
    monkeypatch.setattr(budget, "now", lambda: clock[0])
    with TestClient(app) as client:
        _, model, _ = add_model(client)
        assert client.put('/api/model-settings/bindings', json={"bindings": {"default": model['id']}}).status_code == 200
        with db.SessionLocal() as session:
            config = service.revision_config(session, model['revision_id'])
        yield client, config, clock


def invoke(config, reservation, **kwargs):
    return calls.execute(config, "llm", reservation, lambda key: {
        "result": {"ok": True}, "usage": {"input_tokens": reservation, "output_tokens": 0}}, **kwargs)


def test_long_run_can_exceed_twenty_calls_but_daily_budget_still_blocks(daily):
    """长资料允许超过旧次数上限；缓存不重复计费，下一次请求仍受日预算限制。"""
    client, config, _ = daily
    record = client.post('/api/records', json={"content": "需要多组分析的长资料"}).json()
    run_id = client.get('/api/records/' + record['id']).json()['runs'][0]['id']
    for index in range(30):
        assert invoke(config, 3, run_id=run_id, stage=f'analyze:{index}',
                      request_hash=f'group-{index}') == {"ok": True}
    # 同一任务恢复时复用已成功的组，不增加调用或用量。
    invoke(config, 3, run_id=run_id, stage='analyze:29', request_hash='group-29')
    assert client.get('/api/usage').json()['used_tokens'] == 90
    with pytest.raises(budget.DailyBudgetExceeded):
        invoke(config, 11, run_id=run_id, stage='analyze:merge', request_hash='merge')
    assert client.get('/api/usage/status').json()['blocked']
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id == run_id)) == 30


def test_daily_pause_approval_idempotency_and_next_day(daily, monkeypatch):
    client, config, clock = daily
    invoke(config, 80)
    record = client.post('/api/records', json={"content": "预算暂停后继续"}).json()
    run_id = client.get('/api/records/' + record['id']).json()['runs'][0]['id']
    fake = SimpleNamespace(get_state=lambda _: SimpleNamespace(values=False),
        invoke=lambda *args, **kwargs: invoke(config, 30, run_id=run_id, stage="analyze"))
    monkeypatch.setattr(graph, 'build_graph', lambda saver: fake)
    graph.execute_run(run_id, None)
    with db.SessionLocal() as session:
        run = session.get(ProcessingRun, run_id)
        assert run.status == 'budget_exceeded' and run.scheduled_for is not None
        assert run.attempts == 0 and run.finished_at is None
    assert client.get('/api/usage/status').json()['blocked']
    with pytest.raises(budget.DailyBudgetExceeded):
        invoke(config, 1)
    body = {"id": str(uuid4()), "day": '2026-11-22', "additional_tokens": 50, "reason": '批准继续整理'}
    for _ in range(2):
        response = client.post('/api/usage/approvals', json=body)
        assert response.status_code == 200, response.text
        assert response.json()['daily']['approved_tokens'] == 50
    with db.SessionLocal() as session:
        assert session.get(ProcessingRun, run_id).status == 'queued'
        assert session.scalar(select(func.count()).select_from(TokenBudgetApproval)) == 1
    invoke(config, 30, run_id=run_id, stage='analyze')
    assert client.get('/api/usage').json()['used_tokens'] == 110
    clock[0] += timedelta(days=1)
    today = client.get('/api/usage').json()
    assert today['daily']['limit'] == 100 and today['used_tokens'] == 0
    assert today['periods']['all']['used_tokens'] == 110
    assert client.post('/api/usage/approvals', json={**body, 'id': str(uuid4())}).status_code == 409
    assert client.post('/api/usage/approvals', json={**body, 'additional_tokens': 51}).status_code == 409


def test_approval_never_resumes_cancelled_records(daily):
    client, _, clock = daily
    record = client.post('/api/records', json={'content': '停止后不能因审批被重新启动'}).json()
    run_id = client.get('/api/records/' + record['id']).json()['runs'][0]['id']
    from wiki_app.models import Record

    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        run.status, run.scheduled_for = 'budget_exceeded', budget.window(clock[0])[2]
        session.get(Record, record['id']).status = 'cancelled'
    response = client.post('/api/usage/approvals', json={
        'id': str(uuid4()), 'day': '2026-11-22', 'additional_tokens': 100, 'reason': '不复活取消任务'})
    assert response.status_code == 200
    with db.SessionLocal() as session:
        assert session.get(ProcessingRun, run_id).status == 'budget_exceeded'


def test_activity_timezone_full_history_and_cumulative_baseline(daily, configure):
    client, _, _ = daily
    configure(search={"usage_calls_limit": 1})
    samples = [
        (datetime(2025, 11, 16, 4, tzinfo=timezone.utc), 13, True),
        (datetime(2026, 11, 21, 15, 59, tzinfo=timezone.utc), 7, True),
        (datetime(2026, 11, 21, 16, tzinfo=timezone.utc), 3, True),
        (datetime(2026, 11, 22, 4, tzinfo=timezone.utc), 8, False),
        (datetime(2026, 11, 22, 16, tzinfo=timezone.utc), 100, True),
    ]
    with db.transaction() as session:
        for created, tokens, actual in samples:
            session.add(ModelCall(model="activity-fixture", stage="test", request_hash=str(uuid4()),
                charged_tokens=tokens, input_tokens=tokens if actual else None,
                output_tokens=0 if actual else None, created_at=created))
    result = client.get('/api/usage/activity').json()
    assert result['timezone'] == 'Asia/Shanghai'
    assert result['start'] == '2026-01-01' and result['end'] == '2026-12-31'
    assert result['today'] == '2026-11-22' and len(result['days']) == 365
    assert result['prior'] == {'used_tokens': 13, 'actual_tokens': 13, 'estimated_tokens': 0, 'call_count': 1}
    days = {day['date']: day for day in result['days']}
    assert days['2026-11-22'] == {'date': '2026-11-22', 'used_tokens': 11, 'actual_tokens': 3,
                                  'estimated_tokens': 8, 'call_count': 2}
    assert days['2026-11-21']['used_tokens'] == 7
    assert days['2026-11-23']['used_tokens'] == result['days'][-1]['used_tokens'] == 0
    assert result['days'][0]['used_tokens'] == 0
    assert sum(day['used_tokens'] for day in result['days']) == 18
    assert len(client.get('/api/usage').json()['calls']) == 1
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(ModelCall)) == 5


def test_stage_usage_counts_full_history_with_period_and_estimates(daily, configure):
    client, _, _ = daily
    configure(search={"usage_calls_limit": 1})
    samples = [
        (15, "llm", "relate", 7, True),
        (19, "llm", "wiki", 17, True),
        (22, "llm", "analyze:0", 3, True),
        (22, "llm", "analyze:merge", 8, False),
        (22, "test", "json", 5, True),
        (23, "llm", "wiki", 100, True),
    ]
    with db.transaction() as session:
        for day, operation, stage, tokens, actual in samples:
            session.add(ModelCall(model="stage-fixture", operation=operation, stage=stage, request_hash=str(uuid4()),
                charged_tokens=tokens, input_tokens=tokens if actual else None,
                output_tokens=0 if actual else None, created_at=datetime(2026, 11, day, 4, tzinfo=timezone.utc)))
    usage = client.get("/api/usage").json()
    assert len(usage["calls"]) == 1
    stages = usage["stages"]
    assert stages["day"]["analyze"] == {"used_tokens": 11, "actual_tokens": 3, "estimated_tokens": 8, "call_count": 2}
    assert stages["day"]["test"]["used_tokens"] == 5
    assert "wiki" not in stages["day"] and stages["week"]["wiki"]["used_tokens"] == 17
    assert "relate" not in stages["week"] and stages["month"]["relate"]["used_tokens"] == 7
    for period, values in stages.items():
        for metric in ("used_tokens", "actual_tokens", "estimated_tokens"):
            assert sum(value[metric] for value in values.values()) == usage["periods"][period][metric]


def test_activity_empty_database_does_not_fabricate_usage(daily):
    client, _, _ = daily
    result = client.get('/api/usage/activity').json()
    assert result['prior']['used_tokens'] == 0 and result['prior']['call_count'] == 0
    assert all(day['used_tokens'] == day['actual_tokens'] == day['estimated_tokens'] == day['call_count'] == 0
               for day in result['days'])


def test_activity_leap_year_and_new_year_switch(daily):
    client, _, clock = daily
    clock[0] = datetime(2028, 2, 29, 4, tzinfo=timezone.utc)
    result = client.get('/api/usage/activity').json()
    assert len(result['days']) == 366 and result['today'] == '2028-02-29'
    assert result['days'][59]['date'] == '2028-02-29'
    clock[0] = datetime(2028, 12, 31, 16, tzinfo=timezone.utc)
    result = client.get('/api/usage/activity').json()
    assert result['start'] == result['today'] == '2029-01-01'
    assert result['end'] == '2029-12-31' and len(result['days']) == 365


def test_concurrent_reservations_cannot_overspend(daily):
    client, config, _ = daily

    def attempt(_):
        try:
            invoke(config, 70)
            return True
        except budget.DailyBudgetExceeded:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(attempt, range(2))) == [False, True]
    assert client.get('/api/usage').json()['used_tokens'] == 70
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(ModelCall)) == 1


def test_periods_estimates_and_local_midnight(daily):
    client, _, clock = daily
    samples = [(clock[0], 11, True), (clock[0] - timedelta(days=1), 7, False),
               (datetime(2026, 10, 1, tzinfo=timezone.utc), 5, True),
               (datetime(2025, 12, 31, tzinfo=timezone.utc), 3, True)]
    with db.transaction() as session:
        for created, tokens, actual in samples:
            session.add(ModelCall(model="fixture", stage="test", request_hash=str(uuid4()),
                charged_tokens=tokens, input_tokens=tokens if actual else None,
                output_tokens=0 if actual else None, created_at=created))
    result = client.get('/api/usage').json()
    assert {key: value['used_tokens'] for key, value in result['periods'].items()} == {
        'day': 11, 'week': 18, 'month': 18, 'year': 23, 'all': 26}
    assert result['periods']['week']['estimated_tokens'] == 7
    clock[0] = datetime(2026, 11, 22, 16, tzinfo=timezone.utc)
    assert client.get('/api/usage/status').json()['day'] == '2026-11-23'
    assert client.get('/api/usage/status').json()['used_tokens'] == 0


def test_single_default_ignores_legacy_overrides_and_freezes_revision(daily):
    client, config, _ = daily
    _, second, _ = add_model(client, model="second")
    with db.transaction() as session:
        service.preferences(session).bindings = {'default': config['model_id'], 'analyze': second['id'], 'wiki': second['id']}
    assert client.get('/api/model-settings').json()['bindings'] == {'default': config['model_id']}
    record = client.post('/api/records', json={"content": "单模型任务"}).json()
    run_id = client.get('/api/records/' + record['id']).json()['runs'][0]['id']
    assert client.put('/api/model-settings/bindings', json={'bindings': {'default': second['id']}}).status_code == 200
    with db.transaction() as session:
        for stage in ('analyze:0', 'analyze:merge', 'relate', 'wiki', 'revisit'):
            assert service.resolve_run(session, run_id, stage)['revision_id'] == config['revision_id']
    assert client.put('/api/model-settings/bindings', json={'bindings': {'wiki': second['id']}}).status_code == 422


def test_approval_large_integer_validation_and_next_day_resume(daily):
    client, config, clock = daily
    with pytest.raises(budget.DailyBudgetExceeded):
        invoke(config, 200)
    record = client.post('/api/records', json={'content': '等待次日额度'}).json()
    run_id = client.get('/api/records/' + record['id']).json()['runs'][0]['id']
    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        run.status, run.scheduled_for = 'budget_exceeded', budget.window(clock[0])[2]
    body = {'id': str(uuid4()), 'day': '2026-11-22', 'additional_tokens': 3000000000, 'reason': '大额度整型验收'}
    response = client.post('/api/usage/approvals', json=body)
    assert response.status_code == 200 and response.json()['daily']['approved_tokens'] == 3000000000
    for bad in (0, -1, True, 1.5):
        assert client.post('/api/usage/approvals', json={**body, 'id': str(uuid4()), 'additional_tokens': bad}).status_code == 422
    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        run.status, run.scheduled_for = 'budget_exceeded', budget.window(clock[0])[2]
    clock[0] += timedelta(days=1)
    scheduling.tick(clock[0])
    with db.SessionLocal() as session:
        assert session.get(ProcessingRun, run_id).status == 'queued'
