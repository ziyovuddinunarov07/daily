"""Unit tests for Google Sheets CSV parsing and date matching."""

import unittest
from datetime import date

from bot.sheets import parse_bool_cell, parse_doc_text, parse_sheet_csv, parse_sheet_date


class SheetParserTests(unittest.TestCase):
    def test_parse_sheet_date_common_formats(self) -> None:
        ref = date(2026, 12, 16)
        self.assertEqual(parse_sheet_date("1.12", ref), date(2026, 12, 1))
        self.assertEqual(parse_sheet_date("16.12", ref), date(2026, 12, 16))
        self.assertEqual(parse_sheet_date("09.12", ref), date(2026, 12, 9))
        self.assertEqual(parse_sheet_date("16.12.2026", ref), date(2026, 12, 16))
        self.assertEqual(parse_sheet_date("2026-12-16", ref), date(2026, 12, 16))
        self.assertEqual(parse_sheet_date("16/12", ref), date(2026, 12, 16))
        self.assertEqual(parse_sheet_date("16 Dec", ref), date(2026, 12, 16))
        self.assertEqual(parse_sheet_date("December 16", ref), date(2026, 12, 16))

    def test_parse_sheet_date_year_boundary(self) -> None:
        self.assertEqual(parse_sheet_date("1.01", date(2026, 12, 30)), date(2027, 1, 1))
        self.assertEqual(parse_sheet_date("29.12", date(2027, 1, 2)), date(2026, 12, 29))
        self.assertEqual(parse_sheet_date("29 Feb", date(2028, 2, 1)), date(2028, 2, 29))
        self.assertIsNone(parse_sheet_date("29 Feb", date(2026, 2, 1)))

    def test_parse_sheet_date_invalid(self) -> None:
        ref = date(2026, 12, 16)
        self.assertIsNone(parse_sheet_date("", ref))
        self.assertIsNone(parse_sheet_date("32.12", ref))
        self.assertIsNone(parse_sheet_date("not-a-date", ref))

    def test_parse_bool_cell(self) -> None:
        for truthy in ("TRUE", "true", "Yes", "1", "done", "✅", "✓"):
            self.assertTrue(parse_bool_cell(truthy))
        for falsy in ("FALSE", "false", "", "0", "no"):
            self.assertFalse(parse_bool_cell(falsy))

    def test_parse_sheet_csv_skips_empty_tasks_and_tracks_rows(self) -> None:
        csv_data = (
            "\ufeffDay,Task / Activity,Category,Done\n"
            "1.12,watch 10-11 lessons from P9 premium,Learning,FALSE\n"
            "1.12,find 5 reels for printwell,,FALSE\n"
            "1.12,,,FALSE\n"
            "2.12,read book,,TRUE\n"
            "16.12,finish bot deployment,Work,FALSE\n"
            "16.12,,,FALSE\n"
        )
        tasks = parse_sheet_csv(csv_data, date(2026, 12, 16))
        self.assertEqual(len(tasks), 4)
        self.assertEqual(tasks[0].task_date, date(2026, 12, 1))
        self.assertEqual(tasks[0].row_number, 2)
        self.assertEqual(tasks[0].category, "Learning")
        self.assertFalse(tasks[0].sheet_done)

        self.assertEqual(tasks[2].task_date, date(2026, 12, 2))
        self.assertTrue(tasks[2].sheet_done)
        self.assertEqual(tasks[2].row_number, 5)

        self.assertEqual(tasks[3].task_date, date(2026, 12, 16))
        self.assertEqual(tasks[3].title, "finish bot deployment")

    def test_parse_sheet_csv_does_not_leak_previous_date_across_section_headers(self) -> None:
        csv_data = (
            "Day,Task / Activity,Category,Done\n"
            "16.12,Yesterday task,Learning,FALSE\n"
            "WEEK 3 SECTION HEADER,,,\n"
            ",Unassigned note under section header,,FALSE\n"
            "17.12.,Today task with trailing dot,Work,FALSE\n"
        )
        tasks = parse_sheet_csv(csv_data, date(2026, 12, 17))
        today_tasks = [t for t in tasks if t.task_date == date(2026, 12, 17)]
        yesterday_tasks = [t for t in tasks if t.task_date == date(2026, 12, 16)]
        self.assertEqual([t.title for t in yesterday_tasks], ["Yesterday task"])
        self.assertEqual([t.title for t in today_tasks], ["Today task with trailing dot"])

    def test_parse_google_docs_plain_text_headings_and_tasks(self) -> None:
        doc_text = (
            "Daily Chores Plan\n\n"
            "16.12\n"
            "1. [x] Yesterday finished task\n\n"
            "Thursday, 17 December 2026\n"
            "1. [ ] Read MBA book — 10 pages\n"
            "- Typing lesson — make one-day plan\n"
            "• ✅ Watch 2 lessons from P9 Premium\n"
        )
        tasks = parse_doc_text(doc_text, date(2026, 12, 17))
        today_tasks = [t for t in tasks if t.task_date == date(2026, 12, 17)]
        self.assertEqual(len(today_tasks), 3)
        self.assertEqual(today_tasks[0].title, "Read MBA book — 10 pages")
        self.assertFalse(today_tasks[0].sheet_done)
        self.assertEqual(today_tasks[2].title, "Watch 2 lessons from P9 Premium")
        self.assertTrue(today_tasks[2].sheet_done)


if __name__ == "__main__":
    unittest.main()
