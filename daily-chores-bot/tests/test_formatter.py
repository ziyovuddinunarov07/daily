"""Unit tests for HTML formatting safety, progress bars, and Telegram callback size limits."""

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from bot.formatter import (
    format_checklist,
    format_hourly_briefing,
    format_stats,
    progress_bar,
)
from bot.keyboards import ChoreCb, checklist_keyboard
from bot.models import ChoreTask, DaySummary


class FormatterAndKeyboardTests(unittest.TestCase):
    def test_progress_bar(self) -> None:
        self.assertIn("0%", progress_bar(0, 0))
        self.assertIn("40%", progress_bar(2, 5))
        self.assertIn("100%", progress_bar(5, 5))

    def test_html_escaping_prevents_injection_errors(self) -> None:
        d = date(2026, 12, 16)
        tasks = [
            ChoreTask(
                id=1,
                chat_id=1001,
                task_date=d,
                sheet_row=2,
                title="Fix <script> & deploy > prod",
                category="Dev & Ops <Core>",
                done=False,
                sheet_done=False,
            )
        ]
        summary = DaySummary(d, total=1, completed=0, pending=1, tasks=tasks)
        now = datetime(2026, 12, 16, 14, 0, tzinfo=ZoneInfo("Asia/Tashkent"))
        hourly_text = format_hourly_briefing(summary, now)
        self.assertIn("&lt;script&gt; &amp; deploy &gt; prod", hourly_text)
        self.assertIn("Dev &amp; Ops &lt;Core&gt;", hourly_text)

        checkin_text = format_checklist(summary, is_checkin=True)
        self.assertIn("&lt;script&gt; &amp; deploy &gt; prod", checkin_text)

    def test_callback_data_under_telegram_64_byte_limit(self) -> None:
        d = date(2026, 12, 16)
        long_title = "A" * 120
        tasks = [
            ChoreTask(
                id=999999,
                chat_id=123456789,
                task_date=d,
                sheet_row=150,
                title=long_title,
                category="Learning",
                done=False,
                sheet_done=False,
            )
        ]
        summary = DaySummary(d, total=1, completed=0, pending=1, tasks=tasks)
        kb = checklist_keyboard(
            summary,
            view="c",
            sheet_url="https://docs.google.com/spreadsheets/d/test/edit",
        )
        for row in kb.inline_keyboard:
            for btn in row:
                if btn.callback_data:
                    self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

        sample_cb = ChoreCb(act="tog", tid=999999, d="20261216", v="c").pack()
        self.assertLessEqual(len(sample_cb.encode("utf-8")), 64)

    def test_format_stats_renders_categories_and_days(self) -> None:
        d = date(2026, 12, 16)
        summary = DaySummary(
            task_date=d,
            total=2,
            completed=1,
            pending=1,
            tasks=[
                ChoreTask(1, 1001, d, 2, "Read", "Learning", True, True),
                ChoreTask(2, 1001, d, 3, "Run", "Health", False, False),
            ],
        )
        out = format_stats(summaries=[summary], streak=1, total_done=1, total_tasks=2)
        self.assertIn("Current Streak:", out)
        self.assertIn("Learning", out)
        self.assertIn("Health", out)


if __name__ == "__main__":
    unittest.main()
