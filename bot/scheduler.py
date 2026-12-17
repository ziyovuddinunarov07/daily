"""Resilient hourly & daily check-in scheduler with sleep/wake recovery and idempotency."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

from bot.config import Config
from bot.formatter import format_checklist, format_hourly_briefing, pick_hourly_push_sentence
from bot.keyboards import checklist_keyboard, hourly_briefing_keyboard
from bot.models import DaySummary, UserSettings
from bot.services import sync_user_day
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)


def is_hour_in_window(hour: int, start_hour: int, end_hour: int) -> bool:
    """Return True if hour falls inside [start_hour, end_hour] (supports midnight wrap)."""
    if start_hour <= end_hour:
        return start_hour <= hour <= end_hour
    return hour >= start_hour or hour <= end_hour


class ChoreScheduler:
    """Periodic asyncio scheduler driving hourly task briefings and 23:30 check-ins."""

    def __init__(
        self,
        *,
        bot: Bot,
        config: Config,
        storage: Storage,
        sheets: GoogleSheetClient,
        tick_interval_seconds: float = 20.0,
        hourly_grace_minutes: int = 10,
        checkin_grace_minutes: int = 90,
    ) -> None:
        self.bot = bot
        self.config = config
        self.storage = storage
        self.sheets = sheets
        self.tick_interval_seconds = tick_interval_seconds
        self.hourly_grace_minutes = hourly_grace_minutes
        self.checkin_grace_minutes = checkin_grace_minutes

        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="chore-scheduler")
            logger.info(
                "Scheduler started (tz=%s, default checkin=%02d:%02d)",
                self.config.timezone_name,
                self.config.checkin_hour,
                self.config.checkin_minute,
            )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
            logger.info("Scheduler stopped.")

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.evaluate_and_dispatch()
            except Exception:
                logger.exception("Unexpected error inside scheduler tick")

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.tick_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def evaluate_and_dispatch(self, now: datetime | None = None) -> None:
        """Check all active users and send any due hourly or check-in messages."""
        current = now or datetime.now(self.config.tz)
        users = self.storage.list_active_users()
        if not users:
            return

        for user in users:
            if self.config.allowed_chat_ids and user.chat_id not in self.config.allowed_chat_ids:
                continue
            await self._process_user_checkin(user, current)
            await self._process_user_hourly(user, current)

    async def _process_user_hourly(self, user: UserSettings, now: datetime) -> None:
        if not user.hourly_enabled:
            return

        if user.snoozed_until and now < user.snoozed_until:
            return

        interval = max(15, self.config.reminder_interval_minutes)
        now_minutes = now.hour * 60 + now.minute

        if user.active_start_hour <= user.active_end_hour:
            start_min = user.active_start_hour * 60 + (
                self.config.reminder_start_minute
                if user.active_start_hour == self.config.reminder_start_hour
                else 0
            )
            end_min = user.active_end_hour * 60 + (
                self.config.reminder_end_minute
                if user.active_end_hour == self.config.reminder_end_hour
                else 0
            )
            if now_minutes < start_min:
                return
            slot_index = (now_minutes - start_min) // interval
            slot_total_min = start_min + slot_index * interval
            if slot_total_min > end_min:
                return
            elapsed_minutes = now_minutes - slot_total_min
            if elapsed_minutes > self.hourly_grace_minutes:
                return
            slot_hour, slot_minute = divmod(slot_total_min, 60)
        else:
            # Midnight-wrapping custom window fallback (e.g. 20:00 -> 02:00)
            if not is_hour_in_window(now.hour, user.active_start_hour, user.active_end_hour):
                return
            if now.minute > self.hourly_grace_minutes:
                return
            slot_hour, slot_minute = now.hour, 0

        # Avoid colliding directly with check-in if check-in is set on the exact same slot
        if slot_hour == user.checkin_hour and slot_minute == user.checkin_minute:
            return

        if interval == 60 and slot_minute == 0:
            slot_key = f"{now.strftime('%Y-%m-%d')} {slot_hour:02d}"
        else:
            slot_key = f"{now.strftime('%Y-%m-%d')} {slot_hour:02d}:{slot_minute:02d}"

        if self.storage.was_notified(user.chat_id, "hourly", slot_key):
            return

        today = now.date()
        sync_res = await sync_user_day(self.sheets, self.storage, user.chat_id, today, force=True)
        summary = DaySummary(
            task_date=today,
            total=len(sync_res.tasks),
            completed=sum(1 for t in sync_res.tasks if t.done),
            pending=sum(1 for t in sync_res.tasks if not t.done),
            tasks=sync_res.tasks,
        )

        if summary.total == 0:
            if user.empty_day_mode == "off":
                self.storage.mark_notified(user.chat_id, "hourly", slot_key)
                return
            if user.empty_day_mode == "once":
                empty_slot = today.isoformat()
                if self.storage.was_notified(user.chat_id, "hourly_empty", empty_slot):
                    self.storage.mark_notified(user.chat_id, "hourly", slot_key)
                    return

        if summary.total > 0 and summary.pending == 0 and not user.notify_when_all_done:
            self.storage.mark_notified(user.chat_id, "hourly", slot_key)
            return

        push_sentence = pick_hourly_push_sentence(
            chat_id=user.chat_id,
            task_date=today,
            storage=self.storage,
        )
        text = format_hourly_briefing(
            summary,
            now,
            from_cache=sync_res.from_cache,
            push_sentence=push_sentence,
        )
        markup = hourly_briefing_keyboard(
            today,
            has_tasks=summary.total > 0,
            sheet_url=self.config.sheet_edit_url,
        )

        sent = await self._safe_send_message(user.chat_id, text, reply_markup=markup)
        if sent:
            self.storage.mark_notified(user.chat_id, "hourly", slot_key)
            if summary.total == 0 and user.empty_day_mode == "once":
                self.storage.mark_notified(user.chat_id, "hourly_empty", today.isoformat())

    async def _process_user_checkin(self, user: UserSettings, now: datetime) -> None:
        grace_seconds = self.checkin_grace_minutes * 60
        candidates = [now.date(), now.date() - timedelta(days=1)]

        for target_date in candidates:
            target_dt = datetime(
                target_date.year,
                target_date.month,
                target_date.day,
                user.checkin_hour,
                user.checkin_minute,
                0,
                tzinfo=self.config.tz,
            )
            elapsed = (now - target_dt).total_seconds()
            if not (0 <= elapsed <= grace_seconds):
                continue

            slot_key = target_date.isoformat()
            if self.storage.was_notified(user.chat_id, "checkin", slot_key):
                continue

            sync_res = await sync_user_day(
                self.sheets, self.storage, user.chat_id, target_date, force=True
            )
            summary = DaySummary(
                task_date=target_date,
                total=len(sync_res.tasks),
                completed=sum(1 for t in sync_res.tasks if t.done),
                pending=sum(1 for t in sync_res.tasks if not t.done),
                tasks=sync_res.tasks,
            )
            text = format_checklist(
                summary,
                is_checkin=True,
                confirmed=False,
                from_cache=sync_res.from_cache,
            )
            markup = checklist_keyboard(
                summary,
                view="c",
                sheet_url=self.config.sheet_edit_url,
                confirmed=False,
            )

            sent = await self._safe_send_message(user.chat_id, text, reply_markup=markup)
            if sent:
                self.storage.mark_notified(user.chat_id, "checkin", slot_key)

    async def _safe_send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: object,
    ) -> bool:
        try:
            await self.bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=reply_markup,
            )
            return True
        except TelegramForbiddenError:
            logger.warning("Bot blocked by chat_id=%s; deactivating user.", chat_id)
            self.storage.update_user_settings(chat_id, is_active=False)
            return False
        except TelegramRetryAfter as exc:
            logger.warning("Rate-limited by Telegram for %ss", exc.retry_after)
            await asyncio.sleep(min(float(exc.retry_after), 10.0))
            return False
        except Exception:
            logger.exception("Failed sending scheduled message to chat_id=%s", chat_id)
            return False
