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

from bot.config import BASE_DIR, Config, is_render_environment, load_config
from bot.handlers import AccessAndUserMiddleware, setup_routers
from bot.health import HealthServer
from bot.news import NewsService
from bot.scheduler import ChoreScheduler
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)


def configure_logging(log_level: str, log_dir: Path) -> None:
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

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "bot.log",
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError as exc:
        root.warning("File logging disabled (%s); logging to stdout only.", exc)


def build_bot_session(config: Config) -> AiohttpSession:
    session = AiohttpSession(proxy=config.telegram_proxy)
    if config.force_ipv4 and config.telegram_proxy is None:
        session._connector_init["family"] = socket.AF_INET
    return session


async def register_bot_commands(bot: Bot) -> None:
    commands = [
        BotCommand(command="start", description="Dashboard & sheet status"),
        BotCommand(command="today", description="Today's chores"),
        BotCommand(command="add", description="Add a new chore"),
        BotCommand(command="checkin", description="Evening check-in"),
        BotCommand(command="news", description="World news briefings"),
        BotCommand(command="stats", description="7-day stats & streak"),
        BotCommand(command="day", description="Chores for date (e.g. /day 18.12)"),
        BotCommand(command="sync", description="Sync with Google Sheet"),
        BotCommand(command="connect", description="Connect 2-way Google Sheet URL"),
        BotCommand(command="settings", description="Schedule, snooze & sheet sync"),
        BotCommand(command="help", description="Quick commands guide"),
    ]
    await bot.set_my_commands(commands)


async def run_bot(config: Config | None = None) -> None:
    cfg = config or load_config()
    configure_logging(cfg.log_level, BASE_DIR / "logs")

    health_server: HealthServer | None = None
    if cfg.health_port is not None:
        health_server = HealthServer(host=cfg.health_host, port=cfg.health_port)

    storage = Storage(cfg.database_path, cfg.tz)
    for allowed_id in sorted(cfg.allowed_chat_ids):
        if storage.get_user(allowed_id) is None:
            storage.upsert_user(
                allowed_id,
                default_checkin_hour=cfg.checkin_hour,
                default_checkin_minute=cfg.checkin_minute,
                default_start_hour=cfg.reminder_start_hour,
                default_end_hour=cfg.reminder_end_hour,
            )
            logger.info("Pre-registered allowed chat_id=%s for scheduled alerts", allowed_id)

    if cfg.apps_script_url:
        storage.set_app_setting("apps_script_url", cfg.apps_script_url)
        if is_render_environment():
            storage.set_app_setting("apps_script_render_env_synced", cfg.apps_script_url)
    if cfg.apps_script_secret:
        storage.set_app_setting("apps_script_secret", cfg.apps_script_secret)

    saved_script_url = cfg.apps_script_url or storage.get_app_setting("apps_script_url")
    saved_script_secret = cfg.apps_script_secret or storage.get_app_setting("apps_script_secret")
    sheets = GoogleSheetClient(
        csv_export_url=cfg.csv_export_url,
        apps_script_url=saved_script_url,
        apps_script_secret=saved_script_secret,
        sheet_id=cfg.sheet_id,
        sheet_gid=cfg.sheet_gid,
        service_account_info=cfg.service_account_info,
    )
    if cfg.service_account_info:
        logger.info("2-way Google Sheets sync active via GOOGLE_SERVICE_ACCOUNT_JSON")
    elif saved_script_url:
        logger.info("2-way Google Sheets sync active via Apps Script Web App URL")
    news_service = NewsService(
        api_key=cfg.news_api_key,
        storage=storage,
        provider=cfg.news_provider,
        language=cfg.news_language,
        cache_minutes=cfg.news_cache_minutes,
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
        if health_server is not None:
            await health_server.start()
        me = await bot.get_me()
        if health_server is not None:
            health_server.set_bot_username(me.username)
        logger.info("Connected to Telegram as @%s (id=%s)", me.username, me.id)
        await bot.delete_webhook(drop_pending_updates=False)
        await register_bot_commands(bot)
        scheduler.start()
        await dp.start_polling(
            bot,
            config=cfg,
            storage=storage,
            sheets=sheets,
            news=news_service,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        await scheduler.stop()
        if health_server is not None:
            await health_server.stop()
        await news_service.close()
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
