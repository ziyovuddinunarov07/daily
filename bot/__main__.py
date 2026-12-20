"""Entry point: python -m bot"""
from __future__ import annotations

import logging
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler

from .app import App
from .config import load_config
from .telegram import force_ipv4


def setup_logging(cfg) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        cfg.log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(cfg.log_file, maxBytes=256_000, backupCount=1, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )


def start_health_server(port: int) -> None:
    """For hosts like Render that require an open HTTP port (and uptime pings)."""

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Health)
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    logging.getLogger("bot").info("Health check on :%d", port)


def main() -> None:
    cfg = load_config()
    setup_logging(cfg)
    if cfg.force_ipv4:
        force_ipv4()
    if cfg.port:
        start_health_server(cfg.port)
    try:
        App(cfg).run()
    except KeyboardInterrupt:
        logging.getLogger("bot").info("Stopped")


if __name__ == "__main__":
    main()
