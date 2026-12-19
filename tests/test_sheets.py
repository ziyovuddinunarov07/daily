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

    def test_parse_three_column_sheet_without_category_collision(self) -> None:
        csv_data = (
            "Day,Task / Activity,Done\n"
            "18.12,Read MBA book,TRUE\n"
            "18.12,,FALSE\n"
            "18.12,get book from universiy,FALSE\n"
            "19.12,Plan week,FALSE\n"
        )
        tasks = parse_sheet_csv(csv_data, date(2026, 12, 18))
        self.assertEqual(len(tasks), 3)
        self.assertEqual(tasks[0].row_number, 2)
        self.assertEqual(tasks[0].category, "")
        self.assertTrue(tasks[0].sheet_done)

        # Row 3 was an empty placeholder row (Column B empty), so tasks[1] is exact sheet row 4
        self.assertEqual(tasks[1].row_number, 4)
        self.assertEqual(tasks[1].title, "get book from universiy")
        self.assertEqual(tasks[1].category, "")
        self.assertFalse(tasks[1].sheet_done)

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
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "updated": len(payload.get("tasks", [])),
                        "row_map": {"172": 175},
                    },
                )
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

            # Batch set_all & add_tasks (verifies shifted row_map from Apps Script is returned)
            ok_all, row_map_all, err_all = await client.write_all_done(
                task_date=d, tasks=[(172, "Read MBA book")], done=True
            )
            self.assertTrue(ok_all)
            self.assertIsNone(err_all)
            self.assertEqual(row_map_all, {172: 175})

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

        # Verify misconfigured spreadsheet URL in apps_script_url is blocked before sending POST (preventing HTTP 405)
        never_called = False

        def fail_if_called(req: httpx.Request) -> httpx.Response:
            nonlocal never_called
            never_called = True
            return httpx.Response(405)

        misconfigured_http = httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called))
        misconfigured_client = GoogleSheetClient(
            csv_export_url="https://docs.google.com/spreadsheets/d/test_id/export?format=csv",
            apps_script_url="https://docs.google.com/spreadsheets/d/test_id/edit?usp=sharing",
            http_client=misconfigured_http,
        )
        try:
            ok_mis, reason_mis = await misconfigured_client.ping_writeback()
            self.assertFalse(ok_mis)
            self.assertFalse(never_called)
            self.assertIn("GOOGLE_SHEET_URL", reason_mis)
            self.assertIn("GOOGLE_APPS_SCRIPT_URL", reason_mis)
        finally:
            await misconfigured_http.aclose()

        # Verify ping_writeback auto-adopts sheet_gid onto csv_export_url when sheet_gid was omitted
        gid_http = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "spreadsheet": "Daily Planner",
                        "sheet": "December",
                        "sheet_gid": 1001,
                    },
                )
            )
        )
        gid_client = GoogleSheetClient(
            csv_export_url="https://docs.google.com/spreadsheets/d/test_id/export?format=csv",
            apps_script_url="https://script.google.com/macros/s/abc123/exec",
            sheet_id="test_id",
            sheet_gid=None,
            http_client=gid_http,
        )
        try:
            ok_gid, _ = await gid_client.ping_writeback()
            self.assertTrue(ok_gid)
            self.assertEqual(gid_client.sheet_gid, "1001")
            self.assertIn("gid=1001", gid_client.csv_export_url)
        finally:
            await gid_http.aclose()

    async def test_service_account_sheets_api_v4_sync_batch_and_placeholder_plus_chronological_insert(self) -> None:
        import base64
        import json

        # Build a deterministic valid 1024-bit PKCS#8 RSA key for offline JWT RS256 testing
        p = 6703903964971298549787012499102923063739682910296196688861780721860882015036773488400937149083451713845015929093243025426876941405973284973216824503042159
        q = 6703903964971298549787012499102923063739682910296196688861780721860882015036773488400937149083451713845015929093243025426876941405973284973216824503042857
        n = p * q
        e = 65537
        phi = (p - 1) * (q - 1)
        d = pow(e, -1, phi)

        def der_len(length: int) -> bytes:
            if length < 0x80:
                return bytes([length])
            raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
            return bytes([0x80 | len(raw)]) + raw

        def der_int(val: int) -> bytes:
            if val == 0:
                body = b"\x00"
            else:
                body = val.to_bytes((val.bit_length() + 7) // 8, "big")
                if body[0] & 0x80:
                    body = b"\x00" + body
            return b"\x02" + der_len(len(body)) + body

        def der_seq(items: list[bytes]) -> bytes:
            body = b"".join(items)
            return b"\x30" + der_len(len(body)) + body

        pkcs1 = der_seq(
            [
                der_int(0),
                der_int(n),
                der_int(e),
                der_int(d),
                der_int(p),
                der_int(q),
                der_int(d % (p - 1)),
                der_int(d % (q - 1)),
                der_int(pow(q, -1, p)),
            ]
        )
        # rsaEncryption OID 1.2.840.113549.1.1.1 + NULL
        alg_id = bytes.fromhex("300d06092a864886f70d0101010500")
        octet_pkcs1 = b"\x04" + der_len(len(pkcs1)) + pkcs1
        pkcs8 = der_seq([der_int(0), alg_id, octet_pkcs1])
        pem = (
            "-----BEGIN PRIVATE KEY-----\n"
            + base64.b64encode(pkcs8).decode("ascii")
            + "\n-----END PRIVATE KEY-----"
        )

        # Simulated in-memory Google Sheet (gid=1001, Columns A-C: Day, Task / Activity, Done)
        grid: list[list[object]] = [
            ["Day", "Task / Activity", "Done"],
            ["18.12", "Read MBA book", "FALSE"],          # row 2
            ["18.12", "", "FALSE"],                       # row 3 (blank placeholder)
            ["18.12", "get book from universiy", "FALSE"],  # row 4
            ["19.12", "Morning run", "FALSE"],            # row 5
            ["25.12", "Year-end review", "FALSE"],        # row 6
        ]
        api_calls: list[tuple[str, str, object]] = []

        def parse_a1_cell(a1: str) -> tuple[int, int]:
            # "'Daily Chores'!C4" -> (row_0_based=3, col_0_based=2)
            cell_part = a1.split("!", 1)[1]
            col_char = cell_part[0]
            row_1b = int(cell_part[1:].split(":")[0])
            return row_1b - 1, ord(col_char) - ord("A")

        def sheets_api_handler(request: httpx.Request) -> httpx.Response:
            from urllib.parse import unquote

            if str(request.url).startswith("https://oauth2.googleapis.com/token"):
                form_text = request.content.decode("utf-8")
                self.assertIn("assertion=", form_text)
                return httpx.Response(
                    200, json={"access_token": "ya29.mock_token", "expires_in": 3600}
                )

            url_path = unquote(request.url.path)
            body_obj = json.loads(request.content.decode("utf-8")) if request.content else None
            api_calls.append((request.method, url_path, body_obj))

            self.assertEqual(request.headers.get("Authorization"), "Bearer ya29.mock_token")

            # Metadata GET
            if request.method == "GET" and url_path.endswith("/test_sheet_id"):
                return httpx.Response(
                    200,
                    json={
                        "properties": {"title": "Daily Planner"},
                        "sheets": [
                            {
                                "properties": {
                                    "sheetId": 0,
                                    "title": "Old Tab",
                                    "index": 0,
                                    "gridProperties": {"rowCount": 50},
                                }
                            },
                            {
                                "properties": {
                                    "sheetId": 1001,
                                    "title": "December",
                                    "index": 1,
                                    "gridProperties": {"rowCount": len(grid) + 20},
                                }
                            },
                        ],
                    },
                )

            # values:batchGet
            if request.method == "GET" and url_path.endswith("/values:batchGet"):
                ranges = request.url.params.get_list("ranges")
                value_ranges = []
                for rng in ranges:
                    cell_span = rng.split("!", 1)[1]
                    start_token = cell_span.split(":")[0]
                    row_num = int("".join(ch for ch in start_token if ch.isdigit()))
                    row_vals = (
                        [[ ("TRUE" if v is True else ("FALSE" if v is False else str(v))) for v in grid[row_num - 1] ]]
                        if 1 <= row_num <= len(grid)
                        else []
                    )
                    value_ranges.append({"range": rng, "values": row_vals})
                return httpx.Response(200, json={"valueRanges": value_ranges})

            # values GET A:Z
            if request.method == "GET" and "/values/" in url_path:
                formatted = [
                    [
                        "TRUE" if v is True else ("FALSE" if v is False else str(v))
                        for v in row
                    ]
                    for row in grid
                ]
                return httpx.Response(200, json={"values": formatted})

            # Single cell PUT
            if request.method == "PUT" and "/values/" in url_path:
                self.assertEqual(request.url.params.get("valueInputOption"), "USER_ENTERED")
                a1 = url_path.split("/values/", 1)[1]
                r_idx, c_idx = parse_a1_cell(a1)
                assert isinstance(body_obj, dict)
                val = body_obj["values"][0][0]
                # Ensure genuine boolean write (not string "TRUE"/"FALSE")
                self.assertIsInstance(val, bool)
                grid[r_idx][c_idx] = val
                return httpx.Response(200, json={"updatedCells": 1})

            # Structural spreadsheets:batchUpdate (insertDimension + repeatCell + setDataValidation)
            if request.method == "POST" and url_path.endswith(":batchUpdate") and "/values:" not in url_path:
                assert isinstance(body_obj, dict)
                for req_item in body_obj["requests"]:
                    if "insertDimension" in req_item:
                        ins = req_item["insertDimension"]["range"]
                        self.assertEqual(ins["sheetId"], 1001)
                        start_i, end_i = ins["startIndex"], ins["endIndex"]
                        for offset in range(end_i - start_i):
                            grid.insert(start_i + offset, ["", "", False])
                return httpx.Response(200, json={"replies": []})

            # values:batchUpdate
            if request.method == "POST" and url_path.endswith("/values:batchUpdate"):
                assert isinstance(body_obj, dict)
                self.assertEqual(body_obj["valueInputOption"], "USER_ENTERED")
                for entry in body_obj["data"]:
                    r_idx, c_idx = parse_a1_cell(entry["range"])
                    while r_idx >= len(grid):
                        grid.append(["", "", False])
                    val = entry["values"][0][0]
                    if c_idx == 2:
                        self.assertIsInstance(val, bool)
                    grid[r_idx][c_idx] = val
                return httpx.Response(200, json={"totalUpdatedCells": len(body_obj["data"])})

            return httpx.Response(404, json={"error": {"message": "Unhandled route"}})

        mock_http = httpx.AsyncClient(transport=httpx.MockTransport(sheets_api_handler))
        client = GoogleSheetClient(
            csv_export_url="https://docs.google.com/spreadsheets/d/test_sheet_id/export?format=csv&gid=1001",
            sheet_id="test_sheet_id",
            sheet_gid="1001",
            service_account_info={
                "client_email": "bot-sync@test-proj.iam.gserviceaccount.com",
                "private_key": pem,
                "token_uri": "https://oauth2.googleapis.com/token",
            },
            http_client=mock_http,
        )
        try:
            d18 = date(2026, 12, 18)
            # 1. Fetch fresh tasks -> resolves gid=1001 ('December'), ignores empty row 3, keeps exact row 4
            tasks = await client.fetch_all_tasks(d18, force=True)
            d18_tasks = [t for t in tasks if t.task_date == d18]
            self.assertEqual([(t.row_number, t.title, t.sheet_done) for t in d18_tasks], [
                (2, "Read MBA book", False),
                (4, "get book from universiy", False),
            ])

            # 2. Single toggle on row 4 ('get book from universiy') -> writes boolean True to C4
            ok, actual_row, err = await client.write_task_done(
                row_number=4, task_date=d18, title="get book from universiy", done=True
            )
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(actual_row, 4)
            self.assertIs(grid[3][2], True)

            # 3. Complete All for 18.12 -> single values:batchUpdate setting row 2 and row 4 to True, leaving empty row 3 False
            batch_before = sum(1 for _, p, _ in api_calls if p.endswith("/values:batchUpdate"))
            ok_all, _, err_all = await client.write_all_done(
                task_date=d18,
                tasks=[(2, "Read MBA book"), (4, "get book from universiy")],
                done=True,
            )
            batch_after = sum(1 for _, p, _ in api_calls if p.endswith("/values:batchUpdate"))
            self.assertTrue(ok_all)
            self.assertIsNone(err_all)
            self.assertEqual(batch_after - batch_before, 1)
            self.assertIs(grid[1][2], True)
            self.assertEqual(grid[2][2], "FALSE")  # empty placeholder untouched
            self.assertIs(grid[3][2], True)

            # 4. Add 2 new chores to 18.12 -> 1st fills blank placeholder row 3, 2nd inserts new row 5 right after 18.12 block!
            added_18, add_err = await client.write_new_tasks(
                task_date=d18,
                items=[("Fill placeholder task", ""), ("Inserted overflow task", "")],
            )
            self.assertIsNone(add_err)
            self.assertEqual(added_18, [3, 5])
            self.assertEqual(grid[2], ["18.12", "Fill placeholder task", False])
            self.assertEqual(grid[4], ["18.12", "Inserted overflow task", False])
            # 19.12 shifted cleanly down to row 6 (index 5)
            self.assertEqual(grid[5][0], "19.12")

            # 5. Add chore for 22.12 (does not exist yet) -> inserted chronologically between 19.12 (row 6) and 25.12!
            d22 = date(2026, 12, 22)
            added_22, err_22 = await client.write_new_tasks(
                task_date=d22,
                items=[("Mid-month chronological chore", "")],
            )
            self.assertIsNone(err_22)
            self.assertEqual(added_22, [7])
            self.assertEqual(grid[6], ["22.12", "Mid-month chronological chore", False])
            self.assertEqual(grid[7][0], "25.12")

            # 6. Add chore for 30.12 (later than all existing dates) -> appended after 25.12!
            d30 = date(2026, 12, 30)
            added_30, err_30 = await client.write_new_tasks(
                task_date=d30,
                items=[("End-of-month chore", "")],
            )
            self.assertIsNone(err_30)
            self.assertEqual(added_30, [9])
            self.assertEqual(grid[8], ["30.12", "End-of-month chore", False])
        finally:
            await mock_http.aclose()

        # 7. HTTP 403 permission error returns clear Editor access instruction with Service Account email
        def forbidden_handler(request: httpx.Request) -> httpx.Response:
            if str(request.url).startswith("https://oauth2.googleapis.com/token"):
                return httpx.Response(200, json={"access_token": "ya29.tok", "expires_in": 3600})
            return httpx.Response(
                403,
                json={"error": {"code": 403, "message": "The caller does not have permission"}},
            )

        forbidden_http = httpx.AsyncClient(transport=httpx.MockTransport(forbidden_handler))
        forbidden_client = GoogleSheetClient(
            csv_export_url="https://docs.google.com/spreadsheets/d/test_sheet_id/export?format=csv&gid=1001",
            sheet_id="test_sheet_id",
            sheet_gid="1001",
            service_account_info={
                "client_email": "bot-sync@test-proj.iam.gserviceaccount.com",
                "private_key": pem,
            },
            http_client=forbidden_http,
        )
        try:
            ok_403, _, err_403 = await forbidden_client.write_task_done(
                row_number=2, task_date=date(2026, 12, 18), title="Read MBA book", done=True
            )
            self.assertFalse(ok_403)
            self.assertIn("Editor", err_403 or "")
            self.assertIn("bot-sync@test-proj.iam.gserviceaccount.com", err_403 or "")
        finally:
            await forbidden_http.aclose()


if __name__ == "__main__":
    unittest.main()
