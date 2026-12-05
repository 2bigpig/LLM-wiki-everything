"""复合内容与真实文件验证；设置TEST_DATABASE_URL时全部数据库用随机PG schema。"""

import asyncio
import io
import json
import socket
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock

import pytest
from docx import Document
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from media_fixtures import make_media
from PIL import Image
from sqlalchemy import func, select
from test_workflow import fake_complete

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import content_discovery, ego_session, extraction, media_download, web
from wiki_app.integrations.ego_monitor import EgoConnectionMonitor
from wiki_app.integrations.media import command, probe
from wiki_app.integrations.storage import storage_path
from wiki_app.models import Attachment, CaptureInput, CapturePart, Record, Source, new_id
from wiki_app.modules.processing import graph


def run(client, identifier):
    detail = client.get('/api/records/' + identifier).json()
    graph.execute_run(detail['runs'][0]['id'], InMemorySaver())
    return client.get('/api/records/' + identifier).json()


def png():
    result = io.BytesIO()
    Image.new('RGB', (80, 60), '#426bb4').save(result, format='PNG')
    return result.getvalue()


def test_mixed_page_discovery_is_multilabel_and_main_content_only():
    result = content_discovery.discover_html('''<html><head><title>文章标题</title></head><body>
        <nav><img src="/avatar.png">导航</nav><article>短正文。
        <video src="/main.mp4" poster="/cover.png"></video><img src="/diagram.png">
        <aside><video src="/recommended.mp4"></video></aside></article></body></html>''', 'https://example.com/post')
    assert '短正文' in result['text']
    assert result['media'] == ['https://example.com/main.mp4']
    assert result['images'] == ['https://example.com/diagram.png']
    assert result['metadata']['title'] == '文章标题'
    assert content_discovery.valid_text('好')
    assert not content_discovery.valid_text('\ufffd' * 40)
    assert not content_discovery.valid_text('文章标题', title='文章标题')


def test_douyin_json_matches_video_not_recommendations():
    data = {'items': [{'aweme_id': '123', 'desc': '作者的真实配文',
        'video': {'play_addr': {'url_list': ['https://cdn.example.com/main.mp4', 'https://cdn2.example.com/main.mp4']}}},
        {'aweme_id': '999', 'desc': '推荐作品', 'video': {'play_addr': {'url_list': ['https://cdn.example.com/other.mp4']}}}]}
    result = content_discovery.discover_html('<script type="application/json">' + json.dumps(data) + '</script>',
        'https://www.douyin.com/video/123')
    assert result['text'] == '作者的真实配文'
    assert result['media'] == ['https://cdn.example.com/main.mp4']


def test_downloaded_audio_retry_reuses_file_and_successful_parts(client, monkeypatch):
    fixture = make_media(get_settings().data_dir / 'fixture')
    counts = {'download': 0, 'ocr': 0, 'asr': 0}
    monkeypatch.setattr(web, 'fetch_html', lambda url: ('<article>Rerank 配文内容。'
        '<video src="https://cdn.example.com/a.mp4"></video><img src="/diagram.png"></article>', url))
    monkeypatch.setattr(web, 'fetch_bytes', lambda *a, **kw: (png(), a[0], 'utf-8'))

    def download(url, record_id, version, **kwargs):
        counts['download'] += 1
        path = fixture / 'sample.mp4'
        return Attachment(id=new_id(), record_id=record_id, filename='sample.mp4', derived=True,
            storage_key=path.relative_to(get_settings().data_dir).as_posix(), media_type='video/mp4',
            size=path.stat().st_size, sha256='a' * 64)

    def infer(kind, key):
        counts[kind] += 1
        if kind == 'asr' and counts[kind] == 1:
            raise AppError('转写服务临时失败。', 'inference_failed')
        return {'segments': [{'text': 'Rerank ' + kind, 'start': 0.1, 'end': 1.0, 'bbox': [1, 2, 3, 4]}]}

    monkeypatch.setattr(media_download, 'download_media', download)
    monkeypatch.setattr(extraction, 'inference', infer)
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    response = client.post('/api/captures', data={'text': 'https://example.com/mixed'}, headers={'Idempotency-Key': 'mixed-one'})
    identifier = response.json()['id']
    first = run(client, identifier)
    assert first['coverage']['status'] == 'partial' and first['analyses']
    source_ids = [s['id'] for s in first['sources']]
    item = first['inputs'][0]
    failed = next(p for p in item['parts'] if p['status'] == 'failed')
    assert failed['kind'] == 'audio'  # 下载已落本地，后续只恢复ASR。
    assert 'payload' not in json.dumps(item) and 'storage_key' not in json.dumps(item)
    retry = client.post(f"/api/records/{identifier}/inputs/{item['id']}/parts/{failed['id']}/retry")
    assert retry.status_code == 200, retry.text
    second = run(client, identifier)
    assert second['content_version'] == 2 and second['coverage']['status'] == 'complete'
    assert counts == {'download': 1, 'ocr': 1, 'asr': 2}
    assert any(s['method'] == 'asr' and s['locator']['start'] == 0.1 for s in second['sources'])
    assert all(not client.get('/api/sources/' + sid).json()['stale'] for sid in source_ids)
    assert client.post(f"/api/records/{identifier}/inputs/{item['id']}/parts/{failed['id']}/retry").status_code == 409
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(Record)) == 1
        assert session.scalar(select(func.count()).select_from(Attachment).where(Attachment.derived.is_(True))) == 1
    assert client.post('/api/captures', data={'text': 'https://example.com/mixed'}, headers={'Idempotency-Key': 'mixed-one'}).json()['id'] == identifier

    from wiki_app.modules.library import previews

    previews.generate(previews.pending()[0])
    url = f"/api/records/{identifier}"
    before = client.get(url).json()
    old_thumbnail = before["preview"]["thumbnail_url"]
    changed = client.put(url, json={
        "version": before["version"], "title": before["title"], "notes": "", "purpose": "auto",
        "content": "新增笔记。\nhttps://example.com/mixed",
    }).json()
    pending = client.get(url).json()
    assert pending["preview"]["thumbnail_url"] != old_thumbnail
    assert client.get(pending["preview"]["thumbnail_url"]).content == client.get(old_thumbnail).content
    assert client.post(url + "/update-knowledge", json={"content_version": changed["content_version"]}).status_code == 200
    third = run(client, identifier)
    assert third["status"] == "completed"
    assert counts == {"download": 1, "ocr": 1, "asr": 2}
    assert {s["id"] for s in second["sources"]} < {s["id"] for s in third["sources"] if not s["stale"]}


def test_docx_embedded_images_once_and_retry_keeps_text(client, monkeypatch):
    document = Document()
    document.add_paragraph('Rerank Word 正文。')
    document.add_table(rows=1, cols=1).cell(0, 0).text = '表格原文'
    document.add_picture(io.BytesIO(png()))
    document.add_picture(io.BytesIO(png()))
    file = io.BytesIO()
    document.save(file)
    called = []

    def infer(kind, key):
        called.append(key)
        return {'segments': [{'text': '嵌入图片的文字', 'bbox': [0, 0, 10, 10]}]}

    monkeypatch.setattr(extraction, 'inference', infer)
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    identifier = client.post('/api/captures', files={'files': ('mixed.docx', file.getvalue())}).json()['id']
    detail = run(client, identifier)
    assert len(called) == 1
    sources = detail['sources']
    assert any(s['locator'].get('paragraph') == 1 for s in sources)
    assert any(s['locator'].get('table') == 1 for s in sources)
    image = next(s for s in sources if s['method'] == 'docx_ocr')
    assert len(image['locator']['positions']) == 2


def test_douyin_share_wrapper_supplies_title_without_becoming_evidence(client):
    wrapper = ("&#x20;\n2.00 teo:/ :3pm 05/20 i@C.Ul 从零开始搭建量化策略 # 知识分享 # 股票 "
               "复制此链接，打开Dou音搜索，直接观看。 https://v.douyin.com/known/")
    result = client.post("/api/captures", data={"text": wrapper})
    assert result.status_code == 201
    record = result.json()
    assert record["title"] == "从零开始搭建量化策略"
    detail = client.get("/api/records/" + record["id"]).json()
    assert detail["content"] == wrapper
    assert [item["kind"] for item in detail["inputs"]] == ["url"]
    note = "08:30 量化策略的实验安排。"
    parsed = client.post("/api/captures/recognize", json={"text": note + "\n" + wrapper}).json()
    assert parsed["body"] == note and parsed["share_title"] == record["title"]


def test_metadata_only_and_share_wrapper_never_trigger_llm(client, monkeypatch):
    monkeypatch.setattr(web, 'fetch_html', lambda url: ('<html><head><title>视频标题</title>'
        '<meta property="og:title" content="视频标题"></head><body></body></html>', url))
    monkeypatch.setattr(graph.llm, 'complete', lambda *a, **kw: pytest.fail('标题和分享模板不能触发分析'))
    identifier = client.post('/api/captures', data={'text': '复制打开抖音，看看这个视频 https://example.com/title'}).json()['id']
    detail = run(client, identifier)
    assert not detail['sources'] and not detail['analyses']
    assert detail['coverage']['status'] == 'saved_only'
    assert detail['status'] == 'completed'


def test_login_failure_keeps_caption_and_can_retry_discovery(client, configure, monkeypatch):
    configure(discovery={'ego_enabled': True})
    monkeypatch.setattr(web, 'fetch_html', lambda url: ('<article>Rerank 真实作者配文。</article>', url))
    monkeypatch.setattr(ego_session, 'call_ego', lambda url: (_ for _ in ()).throw(
        AppError('请先在 Ego Lite 登录。', 'browser_authorization_required')))
    monkeypatch.setattr(media_download, 'download_media', lambda *a, **kw: (_ for _ in ()).throw(
        AppError('媒体需要登录。', 'media_download_failed')))
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    identifier = client.post('/api/captures', data={'text': 'https://www.douyin.com/video/123'}).json()['id']
    detail = run(client, identifier)
    assert detail['coverage']['status'] == 'partial'
    assert len(detail['sources']) == 1 and detail['sources'][0]['method'] == 'author_caption'
    pending = next(p for p in detail['inputs'][0]['parts'] if p['kind'] == 'discovery')
    assert pending['status'] == 'waiting_browser'


def test_ego_connection_reads_windows_cli_stderr_without_revealing_details(environment, monkeypatch, configure):
    configure(discovery={"ego_enabled": True})
    monkeypatch.setattr(ego_session, "ego_cli", lambda: "ego-browser.exe")
    monkeypatch.setattr(ego_session, "run_cli", lambda *a: MagicMock(returncode=0, stdout=b"",
        stderr=b"notice\nEVERYTHING_EGO connected\n"))
    assert ego_session.probe_connection()["status"] == "connected"


def test_ego_monitor_shares_running_probe_and_retains_timestamp(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def probe():
        calls.append(1)
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(ego_session, "probe_connection", probe)

    async def scenario():
        monitor = EgoConnectionMonitor(True, 60)
        monitor.start()
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert monitor.state["status"] == "checking"
            manual = asyncio.create_task(monitor.check())
            await asyncio.sleep(0)
            release.set()
            result = await manual
            assert result == monitor.state and result["status"] == "connected"
            assert result["checked_at"] is not None and len(calls) == 1
        finally:
            release.set()
            await monitor.close()

    asyncio.run(scenario())


def test_ego_monitor_periodically_recovers_a_disconnected_browser(monkeypatch):
    calls = []

    def probe():
        calls.append(1)
        if len(calls) == 1:
            raise AppError("浏览器未启动。", "browser_unavailable")

    monkeypatch.setattr(ego_session, "probe_connection", probe)

    async def scenario():
        # 只在测试缩短周期，生产配置最少 15 秒。
        monitor = EgoConnectionMonitor(True, 0.02)
        first = await monitor.check()
        assert first["status"] == "disconnected" and first["checked_at"] is not None
        monitor.start()
        try:
            async with asyncio.timeout(2):
                while monitor.state["status"] != "connected":
                    await asyncio.sleep(0.005)
            assert monitor.state["checked_at"] > first["checked_at"]
        finally:
            await monitor.close()

    asyncio.run(scenario())


def test_ego_transport_checks_public_ip_and_leaves_redirect_to_browser(monkeypatch, capsys):
    import sys
    from io import BytesIO

    fake_input = [
        {"id": 1, "url": "http://127.0.0.1/a", "method": "GET"},
        {"id": 2, "url": "https://example.com/a", "method": "GET"},
    ]
    from types import SimpleNamespace

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(
        "\n".join(json.dumps(line) for line in fake_input).encode())))
    real_fetch = web.fetch_response

    def guarded_fetch(url, limit, **kwargs):
        assert not kwargs["follow_redirects"]
        if url.startswith("http://127."):
            return real_fetch(url, limit, **kwargs)
        return b"", url, 302, {"Location": "/public", "Set-Cookie": "a=1\nb=2"}, "utf-8"

    monkeypatch.setattr(web, "fetch_response", guarded_fetch)
    monkeypatch.setattr(web.socket, "create_connection", lambda *a, **kw: pytest.fail("unexpected network"))
    ego_session.transport()
    results = {line["id"]: line["value"] for line in map(json.loads, capsys.readouterr().out.splitlines())}
    assert results[1]["code"] == "unsafe_url"
    assert results[2]["status"] == 302
    assert results[2]["headers"] == [
        {"name": "Location", "value": "/public"}, {"name": "Set-Cookie", "value": "a=1"},
        {"name": "Set-Cookie", "value": "b=2"}]


def test_cookie_scope_never_crosses_redirect_target():
    headers = ego_session.scoped_headers([{'name': 'session', 'value': 'test-secret', 'domain': 'example.com',
        'path': '/private', 'secure': True, 'expires': -1}])
    assert headers('https://example.com/private/video')['Cookie'] == 'session=test-secret'
    for url in ('https://evil.example/private', 'https://sub.example.com/private',
                'http://example.com/private', 'https://example.com/public'):
        assert 'Cookie' not in headers(url)


def test_silent_video_does_not_run_ocr_or_asr(client, monkeypatch):
    monkeypatch.setattr(extraction, 'probe', lambda p: {'audio': False, 'video': True, 'duration': 3})
    monkeypatch.setattr(extraction, 'inference', lambda *a: pytest.fail('本轮不对视频抽帧OCR'))
    monkeypatch.setattr(graph.llm, 'complete', lambda *a: pytest.fail('静音视频不能编造内容'))
    identifier = client.post('/api/captures', files={'files': ('silent.mp4', b'fixture')}).json()['id']
    detail = run(client, identifier)
    assert detail['coverage']['status'] == 'saved_only' and not detail['sources']


def test_pdf_scan_and_invalid_format_are_separate_parts(client, monkeypatch):
    output = io.BytesIO()
    Image.new('RGB', (80, 60), 'white').save(output, format='PDF')
    monkeypatch.setattr(extraction, 'inference', lambda *a: {'segments': [{'text': 'Rerank 扫描页原文', 'bbox': [0, 0, 20, 20]}]})
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    identifier = client.post('/api/captures', files=[('files', ('scan.pdf', output.getvalue())),
        ('files', ('broken.pdf', b'not a pdf'))]).json()['id']
    detail = run(client, identifier)
    assert detail['coverage']['status'] == 'partial'
    assert any(s['method'] == 'pdf_ocr' and s['locator']['page'] == 1 for s in detail['sources'])
    assert any(i['error_code'] == 'invalid_format' for i in detail['inputs'])


def test_part_retry_rejects_cross_record(client, monkeypatch):
    monkeypatch.setattr(web, 'fetch_html', lambda url: ('<html><title>元数据</title></html>', url))
    first = client.post('/api/captures', data={'text': 'https://example.com/a'}).json()['id']
    detail = run(client, first)
    item = detail['inputs'][0]
    second = client.post('/api/captures', data={'text': '第二条'}).json()['id']
    assert client.post(f"/api/records/{second}/inputs/{item['id']}/parts/{item['parts'][0]['id']}/retry").status_code == 409
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(CapturePart)) == 1
        assert session.scalar(select(func.count()).select_from(CaptureInput)) == 2
        assert session.scalar(select(func.count()).select_from(Source)) == 0


@pytest.mark.parametrize('manifest', [False, True])
def test_real_native_download_proxy_guards_file_and_hls_fragments(environment, monkeypatch, manifest):
    """实际HTTP下载和FFprobe，只把测试域名的已校验IP映射到本机夹具服务器。"""
    fixture = make_media(get_settings().data_dir / 'download-fixture')
    if manifest:
        command(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(fixture / 'sample.mp4'),
            '-c', 'copy', '-hls_time', '1', '-hls_list_size', '0', str(fixture / 'index.m3u8')])

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(fixture)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original = socket.create_connection
    seen = []

    def public(host, port):
        seen.append((host, port))
        assert host == 'media-fixture.example'
        return '93.184.216.34'

    def connect(address, *args, **kwargs):
        if address == ('93.184.216.34', 80):
            address = ('127.0.0.1', server.server_port)
        return original(address, *args, **kwargs)

    monkeypatch.setattr(web, 'public_address', public)
    monkeypatch.setattr(socket, 'create_connection', connect)
    try:
        result = media_download.fetch_media({'url': 'http://media-fixture.example/' + ('index.m3u8' if manifest else 'sample.mp4'),
            'record_id': 'native-download', 'version': 1})
        assert result['size'] > 0
        assert probe(storage_path(result['storage_key']))['audio']
        assert seen and all(host == 'media-fixture.example' for host, port in seen)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_native_downloader_preserves_fake_ip_error(environment, monkeypatch):
    monkeypatch.setattr(web, 'public_address', lambda *a: (_ for _ in ()).throw(AppError('测试Fake-IP排错。', 'fake_ip')))
    with pytest.raises(AppError) as error:
        media_download.fetch_media({'url': 'https://media-fixture.example/video.mp4', 'record_id': 'blocked', 'version': 1})
    assert error.value.code == 'fake_ip'


def test_discovery_switch_preserves_text_without_media(client, configure, monkeypatch):
    configure(discovery={'enabled': False})
    monkeypatch.setattr(web, 'fetch_html', lambda url: ('<article>Rerank 正文<video src="/video.mp4"></video></article>', url))
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    identifier = client.post('/api/captures', data={'text': 'https://example.com/post'}).json()['id']
    detail = run(client, identifier)
    assert [p['kind'] for p in detail['inputs'][0]['parts']] == ['text']


def test_ego_timeout_cleans_only_the_named_task_space(environment, monkeypatch, configure):
    import subprocess
    from pathlib import Path

    configure(discovery={"ego_enabled": True, "ego_interval_seconds": 0.01})
    monkeypatch.setattr(ego_session, "ego_cli", lambda: "ego-browser.exe")
    monkeypatch.setattr(web, "public_address", lambda *a: "93.184.216.34")
    scripts = []

    def execute(cli, source, timeout):
        scripts.append(source)
        if len(scripts) == 1:
            arguments = json.loads(source.split("await capture(", 1)[1][:-2])
            Path(arguments["marker"]).write_text("12", encoding="utf-8")
            raise subprocess.TimeoutExpired(cli, timeout)
        return MagicMock(returncode=0)

    monkeypatch.setattr(ego_session, "run_cli", execute)
    with pytest.raises(AppError, match="超时"):
        ego_session.call_ego("https://example.com/post")
    assert len(scripts) == 2 and "s.id === 12" in scripts[1] and 's.ownership === "agent"' in scripts[1]


def test_metadata_only_retry_discovers_new_content(client, monkeypatch):
    calls = []

    def page(url):
        calls.append(url)
        return ('<title>标题</title>' if len(calls) == 1 else '<article>Rerank 补齐正文</article>'), url

    monkeypatch.setattr(web, 'fetch_html', page)
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    identifier = client.post('/api/captures', data={'text': 'https://example.com/later'}).json()['id']
    first = run(client, identifier)
    item = first['inputs'][0]
    part = item['parts'][0]
    assert part['status'] == 'unavailable'
    assert client.post(f"/api/records/{identifier}/inputs/{item['id']}/parts/{part['id']}/retry").status_code == 200
    second = run(client, identifier)
    assert second['content_version'] == 2 and second['coverage']['status'] == 'complete'
    assert len(calls) == 2 and len(second['sources']) == 1


def test_auxiliary_subtitles_do_not_replace_audio_discovery():
    result = content_discovery.discover_html('<article>正文<video src="/video.mp4">'
        '<track kind="subtitles" src="/captions.vtt"></video></article>', 'https://example.com/post')
    assert result['media'] == ['https://example.com/video.mp4']
    assert result['subtitles'] == ['https://example.com/captions.vtt']


def test_compound_capture_consumed_by_real_postgres_queue(client, monkeypatch):
    """用真正Procrastinate和Postgres检查点跑复合记录，不触碰正式任务队列。"""
    if db.engine.dialect.name != 'postgresql':
        pytest.skip('需要TEST_DATABASE_URL的隔离PostgreSQL')
    from concurrent.futures import ThreadPoolExecutor

    import procrastinate

    from wiki_app import worker
    from wiki_app.models import ProcessingRun, WikiPage

    fetches = []

    def fetch(url):
        fetches.append(url)
        return '<article>Rerank 正文。<img src="/diagram.png"></article>', url

    monkeypatch.setattr(web, 'fetch_html', fetch)
    monkeypatch.setattr(web, 'fetch_bytes', lambda *a, **kw: (png(), a[0], 'utf-8'))
    monkeypatch.setattr(extraction, 'inference', lambda *a: {'segments': [{'text': 'Rerank 图文图片'}]})
    monkeypatch.setattr(graph.llm, 'complete', fake_complete)
    identifier = client.post('/api/captures', data={'text': 'https://example.com/queue-mixed'}).json()['id']
    run_id = client.get('/api/records/' + identifier).json()['runs'][0]['id']
    with PostgresSaver.from_conn_string(get_settings().postgres_dsn) as saver:
        saver.setup()
    queue = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=get_settings().postgres_dsn))

    @queue.task(queue='verify-content')
    def process(run_id):
        worker.process_run.func(run_id=run_id)

    async def consume(identifier, setup=False):
        async with queue.open_async():
            if setup:
                await queue.schema_manager.apply_schema_async()
            await process.configure(lock=identifier, queueing_lock=identifier).defer_async(run_id=identifier)
            await queue.run_worker_async(queues=['verify-content'], wait=False, concurrency=1,
                install_signal_handlers=False, listen_notify=False)

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop if sys.platform == 'win32' else None) as runner:
        runner.run(consume(run_id, setup=True))
    with db.SessionLocal() as session:
        assert session.get(ProcessingRun, run_id).status == 'completed'
        assert session.scalar(select(func.count()).select_from(CapturePart)) == 2
        assert session.scalar(select(func.count()).select_from(Source)) == 2

    url = f"/api/records/{identifier}"
    initial = client.get(url).json()
    active_ids = {source["id"] for source in initial["sources"]}
    with db.SessionLocal() as session:
        wiki_id = session.scalar(select(WikiPage.id))
    changed = client.put(url, json={
        "version": initial["version"], "title": "修改正文并复用网页资料",
        "content": "Rerank 用户补充说明。\nhttps://example.com/queue-mixed?utm_source=test",
        "purpose": "auto", "notes": "",
    }).json()
    assert changed["knowledge_changes"] == ["body"] and changed["knowledge_update_required"]
    pending = client.get(url).json()
    assert len(pending["runs"]) == 1
    assert {source["id"] for source in pending["sources"] if not source["stale"]} == active_ids
    assert client.get(f"/api/wiki/{wiki_id}").json()["knowledge_status"] == "current"
    assert len(fetches) == 1

    def confirm(_):
        return client.post(url + "/update-knowledge", json={"content_version": changed["content_version"]}).json()["id"]

    with ThreadPoolExecutor(max_workers=2) as competing_requests:
        updated_id, duplicate_id = competing_requests.map(confirm, range(2))
    assert updated_id == duplicate_id
    # 以新的事件循环和新的 PostgresSaver 消费已持久化的更新。
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None) as runner:
        runner.run(consume(updated_id))
    updated = client.get(url).json()
    assert updated["status"] == "completed" and len(updated["runs"]) == 2
    assert len(updated["sources"]) == 3
    assert active_ids <= {source["id"] for source in updated["sources"] if not source["stale"]}
    assert len(fetches) == 1
