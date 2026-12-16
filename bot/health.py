"""Lightweight HTTP health-check server for cloud Web Service deployments (e.g. Render)."""

from __future__ import annotations

import logging
import time
from aiohttp import web

logger = logging.getLogger(__name__)


class HealthServer:
    """Minimal aiohttp HTTP server binding 0.0.0.0:$PORT for Render port scans and uptime monitors."""

    def __init__(self, host: str = "0.0.0.0", port: int = 10000) -> None:
        self.host = host
        self.port = port
        self.bound_port: int | None = None
        self._bot_username: str | None = None
        self._started_at: float | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    def set_bot_username(self, username: str | None) -> None:
        self._bot_username = username

    async def _handle_health(self, _request: web.Request) -> web.Response:
        uptime = int(time.monotonic() - self._started_at) if self._started_at is not None else 0
        bot_label = f"@{self._bot_username}" if self._bot_username else "starting"
        return web.json_response(
            {
                "status": "ok",
                "service": "daily-chores-bot",
                "bot": bot_label,
                "uptime_seconds": uptime,
            }
        )

    async def start(self) -> None:
        if self._runner is not None:
            return

        app = web.Application()
        app.router.add_get("/", self._handle_health)
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/healthz", self._handle_health)

        self._started_at = time.monotonic()
        self._runner = web.AppRunner(app, access_log=None, handle_signals=False)
        await self._runner.setup()
        self._site = web.TCPSite(
            self._runner,
            host=self.host,
            port=self.port,
            reuse_address=True,
        )
        await self._site.start()

        server = getattr(self._site, "_server", None)
        sockets = getattr(server, "sockets", None) if server is not None else None
        if sockets:
            self.bound_port = int(sockets[0].getsockname()[1])
        else:
            self.bound_port = self.port

        logger.info(
            "Health-check HTTP server listening on http://%s:%s",
            self.host,
            self.bound_port,
        )

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
            self.bound_port = None
            logger.info("Health-check HTTP server stopped.")
