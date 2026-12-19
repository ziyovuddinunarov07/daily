"""Unit tests for HTML formatting safety, progress bars, and Telegram callback size limits."""

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from bot.formatter import (
    ACCOUNTABILITY_SENTENCES,
    ICON_DONE,
    ICON_PENDING,
    extract_hourly_push_sentence,
    format_add_chore_prompt,
    format_checklist,
    format_help,
    format_hourly_briefing,
    format_stats,
    hourly_progress_squares,
    pick_hourly_push_sentence,
    progress_bar,
    reset_in_memory_push_history,
    task_action_icon,
)
from bot.keyboards import (
    BTN_ADD,
    BTN_CHECKIN,
    BTN_SETTINGS,
    BTN_STATS,
    BTN_TODAY,
    ChoreCb,
    add_chore_date_picker_keyboard,
    add_chore_input_keyboard,
    add_chore_keyboard,
    checklist_keyboard,
    hourly_briefing_keyboard,
    main_reply_keyboard,
    welcome_inline_keyboard,
)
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

    def test_hourly_briefing_redesign_buttons_progress_and_completion(self) -> None:
        reset_in_memory_push_history()
        self.assertGreaterEqual(len(ACCOUNTABILITY_SENTENCES), 60)

        d = date(2026, 12, 17)
        tasks = [
            ChoreTask(1, 1001, d, 2, "Read MBA book — 10 pages", "", True, False),
            ChoreTask(2, 1001, d, 3, "Typing lesson — make a one-day plan", "", True, False),
            ChoreTask(3, 1001, d, 4, "Watch 2 lessons from P9 Premium", "", False, False),
            ChoreTask(4, 1001, d, 5, "Listen to money book", "", False, False),
            ChoreTask(5, 1001, d, 6, "Make strategic plans", "", False, False),
            ChoreTask(6, 1001, d, 7, "Meet with microeconomics teacher", "", False, False),
            ChoreTask(7, 1001, d, 8, "Independent statistics assignment", "", False, False),
        ]
        summary = DaySummary(d, total=7, completed=2, pending=5, tasks=tasks)
        now = datetime(2026, 12, 17, 8, 0, tzinfo=ZoneInfo("Asia/Tashkent"))
        text = format_hourly_briefing(summary, now)

        # Old greeting & manually printed time/date must be completely absent
        self.assertNotIn("Good Morning", text)
        self.assertNotIn("Hourly Focus", text)
        self.assertNotIn("08:00", text)
        self.assertNotIn("17 December 2026", text)
        self.assertNotIn("17.12", text)

        # New visual structure & progress indicators (without horizontal divider bars or old ⬜/✅ icons)
        self.assertNotIn("━", text)
        self.assertNotIn("⬜", text)
        self.assertNotIn("✅", text)
        self.assertIn("📊 <b>DAILY PROGRESS</b>", text)
        self.assertEqual(hourly_progress_squares(2, 7), "🟩🟩🟩▫️▫️▫️▫️▫️▫️▫️")
        self.assertIn("🟩🟩🟩▫️▫️▫️▫️▫️▫️▫️", text)
        self.assertIn("<b>29% COMPLETED (2/7)</b>", text)
        self.assertIn("🎯 <b>YOUR TASKS — 5 REMAINING</b>", text)
        self.assertIn(f"1. {ICON_DONE} Read MBA book — 10 pages", text)
        self.assertIn(f"2. {ICON_DONE} Typing lesson — make a one-day plan", text)
        self.assertIn(f"3. {ICON_PENDING} <b>Watch 2 lessons from P9 Premium</b>", text)
        self.assertIn("💪 <b>Complete your tasks. No excuses.</b>", text)

        # Checklist views must NOT include verbose instructional clutter or old ⬜/✅ icons
        today_checklist = format_checklist(summary, is_checkin=False)
        checkin_checklist = format_checklist(summary, is_checkin=True)
        for rendered_list in (today_checklist, checkin_checklist):
            self.assertNotIn("Tap any task button below", rendered_list)
            self.assertNotIn("Which of today's chores did you complete", rendered_list)
            self.assertNotIn("⬜", rendered_list)
            self.assertNotIn("✅", rendered_list)
            self.assertIn(f"1. {ICON_DONE}", rendered_list)
            self.assertIn(f"3. {ICON_PENDING}", rendered_list)

        # Empty-day hourly notification also must NOT contain date/time or divider lines
        empty_summary = DaySummary(d, total=0, completed=0, pending=0, tasks=[])
        empty_text = format_hourly_briefing(empty_summary, now)
        self.assertNotIn("━", empty_text)
        self.assertNotIn("17.12", empty_text)
        self.assertNotIn("08:00", empty_text)
        self.assertIn("No chores have been added for today yet", empty_text)

        # 100% completion special banner
        all_done_tasks = [
            ChoreTask(t.id, t.chat_id, d, t.sheet_row, t.title, t.category, True, True)
            for t in tasks
        ]
        done_summary = DaySummary(d, total=7, completed=7, pending=0, tasks=all_done_tasks)
        done_text = format_hourly_briefing(done_summary, now)
        self.assertNotIn("━", done_text)
        self.assertIn("🏆 <b>ALL TASKS COMPLETED!</b>", done_text)
        self.assertIn("🔥 <b>Excellent work! You kept your promises to yourself.</b>", done_text)
        self.assertIn("<b>100% COMPLETED (7/7)</b>", done_text)

        # Action buttons on hourly notification include Check Tasks & Add Chore
        doc_url = "https://docs.google.com/spreadsheets/d/1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A/edit?usp=sharing"
        kb = hourly_briefing_keyboard(d, has_tasks=True, sheet_url=doc_url)
        labels = [btn.text for row in kb.inline_keyboard for btn in row]
        self.assertEqual(
            labels,
            [f"{ICON_DONE} Check Tasks", "➕ Add Chore", "🔄 Refresh", "🔕 Snooze 2h", "📄 Sheet"],
        )
        open_btn = kb.inline_keyboard[1][2]
        self.assertEqual(open_btn.url, doc_url)

        # Main reply keyboard keeps exact 5 core buttons and has NO News button
        main_labels = [btn.text for row in main_reply_keyboard().keyboard for btn in row]
        self.assertEqual(
            main_labels,
            [BTN_TODAY, BTN_ADD, BTN_CHECKIN, BTN_STATS, BTN_SETTINGS],
        )
        self.assertTrue(all("News" not in lbl for lbl in main_labels))

        welcome_labels = [
            btn.text for row in welcome_inline_keyboard(d, doc_url).inline_keyboard for btn in row
        ]
        self.assertTrue(all("News" not in lbl for lbl in welcome_labels))
        self.assertNotIn("/news", format_help("23:30", "Asia/Tashkent"))
        prompt_text = format_add_chore_prompt(d, d)
        self.assertIn("Add Chore", prompt_text)
        add_kb = add_chore_keyboard(d, d)
        for row in add_kb.inline_keyboard:
            for btn in row:
                if btn.callback_data:
                    self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

        # Expanded task picker keyboard stays under 64 bytes per callback
        picker_kb = hourly_briefing_keyboard(
            d, has_tasks=True, sheet_url=doc_url, summary=summary, picking=True
        )
        for row in picker_kb.inline_keyboard:
            for btn in row:
                if btn.callback_data:
                    self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

        # Smart activity icons helper still works
        self.assertEqual(task_action_icon("read MBA book 10 page"), "📖")
        self.assertEqual(task_action_icon("typing lesson make one day plan"), "⌨️")

        # 17 hourly notifications in a single day (07:00..23:00) never repeat a sentence
        seen_day1 = [
            pick_hourly_push_sentence(chat_id=1001, task_date=d) for _ in range(17)
        ]
        self.assertEqual(len(set(seen_day1)), 17)

        # Plain-text sentence extractor preserves header across in-place task toggles
        plain_rendered = text.replace("<b>", "").replace("</b>", "")
        extracted = extract_hourly_push_sentence(plain_rendered)
        self.assertIsNotNone(extracted)
        self.assertIn(extracted, text)
        plain_done = done_text.replace("<b>", "").replace("</b>", "")
        self.assertIsNone(extract_hourly_push_sentence(plain_done))

    def test_month_end_calendar_date_picker_grid_and_highlights(self) -> None:
        today = date(2026, 12, 18)
        selected = date(2026, 12, 22)

        # Default current-month grid: 18.12 through 31.12 inclusive (14 days) in rows of 4
        kb = add_chore_date_picker_keyboard(today, selected_date=selected)
        day_rows = kb.inline_keyboard[:-1]
        self.assertEqual([len(r) for r in day_rows], [4, 4, 4, 2])

        day_labels = [btn.text for r in day_rows for btn in r]
        self.assertEqual(len(day_labels), 14)
        self.assertEqual(day_labels[0], f"{ICON_DONE} 18.12")
        self.assertEqual(day_labels[1], "19.12")
        self.assertEqual(day_labels[4], "✅ 22.12")
        self.assertEqual(day_labels[-1], "31.12")

        bottom_labels = [btn.text for btn in kb.inline_keyboard[-1]]
        self.assertEqual(bottom_labels, ["Next Month ▶", "❌ Cancel"])

        # Future month grid (Jan 2027): 01.01 through 31.01 + Prev/Next Month + Cancel
        jan_kb = add_chore_date_picker_keyboard(
            today, month_start=date(2027, 1, 1)
        )
        jan_all_labels = [btn.text for r in jan_kb.inline_keyboard for btn in r]
        self.assertIn("01.01", jan_all_labels)
        self.assertIn("31.01", jan_all_labels)
        self.assertIn("◀ Prev Month", jan_all_labels)
        self.assertIn("Next Month ▶", jan_all_labels)
        self.assertIn("❌ Cancel", jan_all_labels)

        # Input step keyboard has Change Date & Cancel; all callback_data <= 64 bytes
        in_kb = add_chore_input_keyboard(selected)
        self.assertEqual(
            [btn.text for btn in in_kb.inline_keyboard[0]],
            ["◀ Change Date", "❌ Cancel"],
        )
        for markup in (kb, jan_kb, in_kb):
            for row in markup.inline_keyboard:
                for btn in row:
                    if btn.callback_data:
                        self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

        prompt = format_add_chore_prompt(selected, today)
        self.assertIn("Add Chore — 22.12", prompt)
        self.assertIn("Type chore below", prompt)


if __name__ == "__main__":
    unittest.main()
