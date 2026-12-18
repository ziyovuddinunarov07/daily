"""Unit tests for Google Sheets CSV parsing and date matching."""

import unittest
from datetime import date

import httpx

from bot.sheets import (
    GoogleSheetClient,
    parse_bool_cell,
    parse_doc_text,
    parse_sheet_csv,
    parse_sheet_date,
)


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


class SheetTwoWayWritebackTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_way_toggle_batch_add_and_html_login_detection(self) -> None:
        captured_payloads: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            if request.method == "GET":
                csv_body = (
                    "Day,Task / Activity,Category,Done\n"
                    "18.12,Read MBA book,Learning,FALSE\n"
                )
                return httpx.Response(200, text=csv_body, headers={"content-type": "text/csv"})

            payload = json.loads(request.content.decode("utf-8"))
            captured_payloads.append(payload)
            act = payload.get("action")
            if act == "ping":
                return httpx.Response(
                    200,
                    json={"ok": True, "spreadsheet": "Daily Planner", "sheet": "Daily Chores"},
                )
            if act == "toggle":
                if payload.get("title") == "Missing row":
                    return httpx.Response(200, json={"ok": False, "error": "row_not_found"})
                return httpx.Response(200, json={"ok": True, "row": payload["row_number"], "done": payload["done"]})
            if act == "set_all":
                return httpx.Response(200, json={"ok": True, "updated": len(payload.get("tasks", []))})
            if act == "add_tasks":
                count = len(payload.get("tasks", []))
                return httpx.Response(
                    200,
                    json={"ok": True, "rows": [172 + i for i in range(count)]},
                )
            return httpx.Response(200, json={"ok": False, "error": "unknown"})

        mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = GoogleSheetClient(
            csv_export_url="https://docs.google.com/spreadsheets/d/test_id/export?format=csv",
            apps_script_url="https://script.google.com/macros/s/abc123/exec",
            sheet_id="test_id",
            sheet_gid="0",
            http_client=mock_http,
        )
        try:
            d = date(2026, 12, 18)
            ok_ping, label = await client.ping_writeback()
            self.assertTrue(ok_ping)
            self.assertEqual(label, "Daily Planner (Daily Chores)")

            # Prime CSV cache then confirm toggle invalidates cache and checks JSON ok=True
            cached = await client.fetch_all_tasks(d)
            self.assertEqual(len(cached), 1)
            self.assertIsNotNone(client._cached_tasks)

            ok_tog = await client.push_task_done(
                row_number=172, task_date=d, title="Read MBA book", done=True
            )
            self.assertTrue(ok_tog)
            self.assertIsNone(client._cached_tasks)
            self.assertEqual(captured_payloads[-1]["sheet_id"], "test_id")
            self.assertEqual(captured_payloads[-1]["done"], True)

            # JSON ok=False MUST return False (not silently succeed on HTTP 200)
            bad_tog = await client.push_task_done(
                row_number=999, task_date=d, title="Missing row", done=True
            )
            self.assertFalse(bad_tog)

            # Batch set_all & add_tasks
            ok_all = await client.push_set_all_done(
                task_date=d, tasks=[(172, "Read MBA book")], done=True
            )
            self.assertTrue(ok_all)

            rows = await client.push_add_tasks(
                task_date=d, items=[("Workout 30m", "Health"), ("Plan tomorrow", "Strategy")]
            )
            self.assertEqual(rows, [172, 173])
        finally:
            await mock_http.aclose()

        # Verify HTML login page (misconfigured Apps Script permissions) is rejected cleanly
        html_http = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    text="<!DOCTYPE html><html><body>Sign in</body></html>",
                    headers={"content-type": "text/html"},
                )
            )
        )
        bad_client = GoogleSheetClient(
            csv_export_url="https://docs.google.com/spreadsheets/d/test_id/export?format=csv",
            apps_script_url="https://script.google.com/macros/s/abc123/exec",
            http_client=html_http,
        )
        try:
            ok_html, reason = await bad_client.ping_writeback()
            self.assertFalse(ok_html)
            self.assertIn("Anyone", reason)
        finally:
            await html_http.aclose()


if __name__ == "__main__":
    unittest.main()
