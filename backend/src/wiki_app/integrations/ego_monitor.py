"""API 生命周期内缓存 Ego Lite 的连接结果，自动与手动检查共用同一次探测。"""

import asyncio
import logging
from datetime import datetime, timezone

from wiki_app.errors import AppError
from wiki_app.integrations import ego_session

logger = logging.getLogger(__name__)


class EgoConnectionMonitor:
    def __init__(self, enabled: bool, interval: float):
        self.enabled = enabled
        self.interval = interval
        self.state = {"provider": "ego", "enabled": enabled,
                      "status": "checking" if enabled else "disconnected", "checked_at": None}
        self.last_check = None
        self.in_flight = None
        self.stopping = asyncio.Event()
        self.runner = None

    def start(self):
        if self.enabled:
            self.runner = asyncio.create_task(self.run())

    async def close(self):
        self.stopping.set()
        if self.runner:
            await self.runner
        if self.in_flight:
            await self.in_flight

    async def check(self):
        if not self.enabled or self.stopping.is_set():
            return self.state
        if self.in_flight is None or self.in_flight.done():
            self.in_flight = asyncio.create_task(self.probe())
        # HTTP 请求取消时，其他等待者和下次读取仍可使用本轮结果。
        return await asyncio.shield(self.in_flight)

    async def probe(self):
        status, message = "connected", ""
        try:
            await asyncio.to_thread(ego_session.probe_connection)
        except AppError as exc:
            status, message = "disconnected", exc.message
        except Exception as exc:
            logger.warning("Ego Lite 连接检查异常 type=%s", type(exc).__name__)
            status, message = "disconnected", "无法检查 Ego Lite 的连接。"
        self.last_check = asyncio.get_running_loop().time()
        self.state = {**self.state, "status": status, "message": message,
                      "checked_at": datetime.now(timezone.utc)}
        return self.state

    async def run(self):
        loop = asyncio.get_running_loop()
        while not self.stopping.is_set():
            remaining = self.interval - (loop.time() - self.last_check) if self.last_check is not None else 0
            if remaining > 0:
                try:
                    await asyncio.wait_for(self.stopping.wait(), timeout=remaining)
                except TimeoutError:
                    pass
            else:
                await self.check()
