"""Handlers for the interactive in-Telegram World News dashboard and category feeds."""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.config import Config
from bot.formatter import format_news_dashboard, format_news_feed, format_welcome
from bot.keyboards import (
    BTN_NEWS,
    NewsCb,
    news_dashboard_keyboard,
    news_feed_keyboard,
    welcome_inline_keyboard,
)
from bot.models import DaySummary
from bot.news import NEWS_CATEGORIES, NewsService
from bot.services import sync_user_day
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)
router = Router(name="news")


async def _safe_edit_news_message(
    message: Message,
    text: str,
    *,
    reply_markup: object,
) -> bool:
    try:
        await message.edit_text(
            text=text,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return True
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return False
        raise


@router.message(Command("news"))
@router.message(F.text == BTN_NEWS)
async def cmd_news(message: Message, config: Config) -> None:
    """Open the main World News dashboard directly inside Telegram."""
    text = format_news_dashboard(
        tz_name=config.timezone_name,
        language=config.news_language,
    )
    await message.answer(
        text,
        reply_markup=news_dashboard_keyboard(),
        disable_web_page_preview=True,
    )


@router.callback_query(NewsCb.filter())
async def on_news_callback(
    callback: CallbackQuery,
    callback_data: NewsCb,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
    news: NewsService,
) -> None:
    if not callback.message:
        await callback.answer()
        return

    chat_id = callback.message.chat.id
    act = callback_data.act

    if act == "noop":
        await callback.answer(f"Page {callback_data.p}")
        return

    if act == "dref":
        news.reset_refresh_cooldowns(chat_id)
        text = format_news_dashboard(
            tz_name=config.timezone_name,
            language=config.news_language,
        )
        await _safe_edit_news_message(
            callback.message,
            text,
            reply_markup=news_dashboard_keyboard(),
        )
        await callback.answer("🔄 News feeds ready — select any category!")
        return

    if act == "menu":
        text = format_news_dashboard(
            tz_name=config.timezone_name,
            language=config.news_language,
        )
        await _safe_edit_news_message(
            callback.message,
            text,
            reply_markup=news_dashboard_keyboard(),
        )
        await callback.answer()
        return

    if act == "home":
        now = datetime.now(config.tz)
        today = now.date()
        sync_res = await sync_user_day(sheets, storage, chat_id, today, force=False)
        summary = DaySummary(
            task_date=today,
            total=len(sync_res.tasks),
            completed=sum(1 for t in sync_res.tasks if t.done),
            pending=sum(1 for t in sync_res.tasks if not t.done),
            tasks=sync_res.tasks,
        )
        user = storage.get_user(chat_id)
        checkin_str = (
            f"{user.checkin_hour:02d}:{user.checkin_minute:02d}"
            if user
            else f"{config.checkin_hour:02d}:{config.checkin_minute:02d}"
        )
        first_name = (
            callback.from_user.first_name
            if callback.from_user and callback.from_user.first_name
            else (user.first_name if user else "")
        )
        two_way_on = bool(getattr(sheets, "has_writeback", False) or config.apps_script_url)
        text = format_welcome(
            first_name=first_name,
            summary=summary,
            tz_name=config.timezone_name,
            checkin_time=checkin_str,
            chat_id=chat_id,
            from_cache=sync_res.from_cache,
            two_way_enabled=two_way_on,
        )
        await _safe_edit_news_message(
            callback.message,
            text,
            reply_markup=welcome_inline_keyboard(today, config.sheet_edit_url),
        )
        await callback.answer("🏠 Back to Main Menu")
        return

    if act in {"cat", "page", "ref"}:
        cat_key = callback_data.cat
        if cat_key not in NEWS_CATEGORIES:
            await callback.answer("Unknown news category.", show_alert=False)
            return

        force_refresh = act == "ref"
        feed = await news.get_category_feed(
            cat_key,
            chat_id=chat_id,
            force_refresh=force_refresh,
            language=config.news_language,
        )
        text, clamped_page, total_pages, page_articles = format_news_feed(
            feed,
            page=callback_data.p,
            per_page=config.news_articles_per_page,
            tz=config.tz,
            tz_name=config.timezone_name,
        )
        news.record_shown_articles(chat_id, cat_key, page_articles)
        markup = news_feed_keyboard(
            cat_key,
            page=clamped_page,
            total_pages=total_pages,
        )
        changed = await _safe_edit_news_message(
            callback.message,
            text,
            reply_markup=markup,
        )

        toast = ""
        if force_refresh:
            if feed.error_kind == "rate_limit":
                toast = "⏳ Daily API limit reached"
            elif feed.error_kind:
                toast = "⚠️ Could not refresh news"
            elif changed:
                toast = "🔄 News feed updated!"
            else:
                toast = "✅ Already showing the latest stories"
        await callback.answer(toast or None)
        return

    await callback.answer()
