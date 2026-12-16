"""Main entry point for the Daily Chores Telegram Bot."""

from __future__ import annotations

import asyncio
import logging
import socket
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import BASE_DIR, Config, load_config
from bot.handlers import AccessAndUserMiddleware, setup_routers
from bot.scheduler import ChoreScheduler
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)


def configure_logging(log_level: str, log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(getattr(logging, log_level, logging.INFO))
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        log_dir / "bot.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)


def build_bot_session(config: Config) -> AiohttpSession:
    session = AiohttpSession(proxy=config.telegram_proxy)
    if config.force_ipv4 and config.telegram_proxy is None:
        session._connector_init["family"] = socket.AF_INET
    return session


async def register_bot_commands(bot: Bot) -> None:
    commands = [
        BotCommand(command="start", description="Open welcome dashboard & sync sheet"),
        BotCommand(command="today", description="View & tick today's chores"),
        BotCommand(command="checkin", description="Open today's 23:30 check-in checklist"),
        BotCommand(command="stats", description="View 7-day analytics & streak"),
        BotCommand(command="day", description="View chores for a specific date (e.g. /day 4.12)"),
        BotCommand(command="sync", description="Force sync from Google Sheets now"),
        BotCommand(command="settings", description="Configure hourly window, check-in & snooze"),
        BotCommand(command="help", description="Show commands and sheet format"),
    ]
    await bot.set_my_commands(commands)


async def run_bot(config: Config | None = None) -> None:
    cfg = config or load_config()
    configure_logging(cfg.log_level, BASE_DIR / "logs")

    storage = Storage(cfg.database_path, cfg.tz)
    sheets = GoogleSheetClient(
        csv_export_url=cfg.csv_export_url,
        apps_script_url=cfg.apps_script_url,
        apps_script_secret=cfg.apps_script_secret,
    )
    session = build_bot_session(cfg)
    bot = Bot(
        token=cfg.bot_token,
        session=session,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )

    dp = Dispatcher()
    middleware = AccessAndUserMiddleware(cfg, storage)
    dp.message.outer_middleware(middleware)
    dp.callback_query.outer_middleware(middleware)
    dp.include_router(setup_routers())

    scheduler = ChoreScheduler(
        bot=bot,
        config=cfg,
        storage=storage,
        sheets=sheets,
    )

    try:
        me = await bot.get_me()
        logger.info("Connected to Telegram as @%s (id=%s)", me.username, me.id)
        await bot.delete_webhook(drop_pending_updates=False)
        await register_bot_commands(bot)
        scheduler.start()
        await dp.start_polling(
            bot,
            config=cfg,
            storage=storage,
            sheets=sheets,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        await scheduler.stop()
        await sheets.close()
        await bot.session.close()
        storage.close()
        logger.info("Shutdown complete.")


def main() -> None:
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
