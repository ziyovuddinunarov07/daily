"""Telegram bot routers and middleware."""

from aiogram import Router

from bot.handlers.chores import router as chores_router
from bot.handlers.common import AccessAndUserMiddleware, router as common_router
from bot.handlers.news import router as news_router
from bot.handlers.settings import router as settings_router


def setup_routers() -> Router:
    root = Router(name="root")
    root.include_router(common_router)
    root.include_router(chores_router)
    root.include_router(news_router)
    root.include_router(settings_router)
    return root


__all__ = ["AccessAndUserMiddleware", "setup_routers"]
