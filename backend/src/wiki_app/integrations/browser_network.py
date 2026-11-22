"""一次性浏览器的公网出口：固定连接IP，保留Chrome自身TLS/HTTP2，不接管系统代理。"""

import select
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import web
from wiki_app.modules.library.service import normalize_url


@contextmanager
def public_browser_network(deadline, max_transfer_bytes=None):
    """仅绑定随机回环端口；任务结束关闭，外部无入口，也不能访问内网目标。"""
    errors = []
    total, guard = [0], threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass  # 不记录带签名的URL、Cookie或Authorization。

        def handle(self):
            self.connection.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                super().handle()
            except (OSError, ValueError):
                pass

        def forward(self, tunnel=False):
            remote = None
            try:
                url = normalize_url("https://" + self.path + "/" if tunnel else self.path)
                parts = urlsplit(url)
                port = parts.port or (443 if parts.scheme == "https" else 80)
                address = web.public_address(parts.hostname, port)
                # connect()只接受已校验IP；浏览器原生TLS继续验证原域名证书。
                remote = socket.create_connection((address, port), timeout=max(0.1, min(5, deadline - time.monotonic())))
                if tunnel:
                    self.send_response(200, "Connection Established")
                    self.end_headers()
                else:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size < 0 or size > get_settings().web_max_bytes or self.headers.get("Transfer-Encoding"):
                        raise AppError("网页请求超过安全上限。", "too_large")
                    path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
                    headers = {key: value for key, value in self.headers.items()
                               if key.lower() not in ("host", "connection", "proxy-connection", "proxy-authorization")}
                    headers.update(Host=parts.netloc, Connection="close")
                    request = f"{self.command} {path} HTTP/1.1\r\n" + "".join(f"{key}: {value}\r\n" for key, value in headers.items()) + "\r\n"
                    remote.sendall(request.encode("latin-1") + (self.rfile.read(size) if size else b""))
                transferred = 0
                # 连接生命周期与总传输量有上限，页面不能保持后台长连接。
                limit = max_transfer_bytes or get_settings().preview.browser_max_transfer_bytes
                while time.monotonic() < deadline and transferred <= limit:
                    readable, _, _ = select.select([self.connection, remote], [], [], min(0.5, max(0, deadline - time.monotonic())))
                    for source in readable:
                        block = source.recv(65536)
                        if not block:
                            return
                        transferred += len(block)
                        with guard:
                            total[0] += len(block)
                            if total[0] > limit:
                                raise AppError("读取传输量超过安全上限。", "too_large")
                        destination = remote if source is self.connection else self.connection
                        destination.sendall(block)
            except AppError as exc:
                errors.append(exc)
                self.send_error(403)
            except (OSError, ValueError):
                pass
            finally:
                self.close_connection = True
                if remote:
                    remote.close()

        def do_CONNECT(self):
            self.forward(tunnel=True)

        def do_GET(self):
            self.forward()

        do_HEAD = do_GET
        do_POST = do_GET

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", errors
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
