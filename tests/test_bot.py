import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from bot import ui
from bot.app import App
from bot.config import Config
from bot.schedule import due_slot
from bot.sheet import Task, parse_csv, parse_day, split_titles, task_key

TZ = timezone(timedelta(hours=5))
SAMPLE = """Day,Task / Activity,Done
20.12,old task,FALSE
21.12,watch lesson,FALSE
21.12,read MBA book,TRUE
21.12,"listen, money book",FALSE
21.12,,FALSE
,merged row task,FALSE
22.12,tomorrow task,FALSE
"""


def make_cfg(tmp: str, **kw) -> Config:
    base = Config(
        token="x", sheet_id="sid", sheet_gid="1001", script_url="https://script.google.com/macros/s/X/exec",
        script_secret="s", owner_chat_id=42, tz=TZ, day_start=time(7), day_end=time(23),
        urgent_from=time(12), urgent_below=50, sync_seconds=30, state_file=Path(tmp) / "state.json",
        log_file=Path(tmp) / "bot.log", port=None, force_ipv4=False, log_level="INFO",
    )
    return replace(base, **kw)


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.deleted, self.answers = [], [], [], []
        self.next_id = 100

    def send(self, chat_id, text, markup=None, notify=True):
        self.next_id += 1
        self.sent.append({"id": self.next_id, "text": text, "kb": markup, "notify": notify})
        return {"message_id": self.next_id}

    def edit(self, chat_id, message_id, text, markup):
        self.edits.append({"id": message_id, "text": text, "kb": markup})

    def delete(self, chat_id, message_id):
        self.deleted.append(message_id)

    def answer(self, cid, text=None, alert=False):
        self.answers.append((text, alert))

    def call(self, method, **kw):
        return {}


class FakeSheet:
    writable = True

    def __init__(self, csv_text=SAMPLE):
        self.csv = csv_text
        self.sets, self.adds = [], []

    def fetch(self, today):
        return parse_csv(self.csv, today)

    def set_done(self, day, row, title, done):
        self.sets.append((day, row, title, done))
        return {"ok": True, "row": row}

    def add(self, day, titles):
        self.adds.append((day, titles))
        return {"ok": True, "rows": [50 + i for i in range(len(titles))]}


class ParsingTests(unittest.TestCase):
    def test_parse_day_year_inference(self):
        today = date(2026, 12, 21)
        self.assertEqual(parse_day("28.12", today), date(2026, 12, 28))
        self.assertEqual(parse_day("5.01", today), date(2027, 1, 5))
        self.assertEqual(parse_day("5.1", today), date(2027, 1, 5))
        self.assertEqual(parse_day("5.1", date(2026, 10, 3)), date(2026, 10, 5))
        self.assertEqual(parse_day("2026-12-21", today), date(2026, 12, 21))
        self.assertEqual(parse_day("21.12.2026", today), date(2026, 12, 21))
        self.assertIsNone(parse_day("Day", today))
        self.assertIsNone(parse_day("31.02", today))

    def test_parse_csv(self):
        tasks = parse_csv(SAMPLE, date(2026, 12, 21))
        today = [t for t in tasks if t.day == date(2026, 12, 21)]
        self.assertEqual([t.title for t in today],
                         ["watch lesson", "read MBA book", "listen, money book", "merged row task"])
        self.assertEqual([t.row for t in today], [3, 4, 5, 7])
        self.assertEqual([t.done for t in today], [False, True, False, False])

    def test_split_titles(self):
        self.assertEqual(split_titles("- a\n\u2022 b\n1. c\n10 pages\n\n"), ["a", "b", "c", "10 pages"])


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg(tempfile.mkdtemp())

    def at(self, h, m):
        return datetime(2026, 12, 21, h, m, tzinfo=TZ)

    def test_hourly_window(self):
        self.assertIsNone(due_slot(self.at(6, 59), self.cfg, 0, 3))
        self.assertEqual(due_slot(self.at(7, 0), self.cfg, 0, 3), self.at(7, 0))
        self.assertEqual(due_slot(self.at(7, 15), self.cfg, 0, 3), self.at(7, 0))
        self.assertIsNone(due_slot(self.at(7, 30), self.cfg, 0, 3))  # half-hours only after 12:00
        self.assertEqual(due_slot(self.at(23, 0), self.cfg, 2, 3), self.at(23, 0))
        self.assertIsNone(due_slot(self.at(23, 30), self.cfg, 0, 3))
        self.assertIsNone(due_slot(self.at(9, 0), self.cfg, 3, 3))  # all done

    def test_every_30_min_after_noon_below_half(self):
        self.assertEqual(due_slot(self.at(12, 30), self.cfg, 1, 3), self.at(12, 30))
        self.assertEqual(due_slot(self.at(22, 31), self.cfg, 0, 3), self.at(22, 30))
        self.assertIsNone(due_slot(self.at(12, 30), self.cfg, 2, 4))  # exactly 50% -> hourly
        self.assertIsNone(due_slot(self.at(12, 30), self.cfg, 2, 3))


class UiTests(unittest.TestCase):
    def test_callback_data_fits(self):
        tasks = [Task(12345, date(2026, 12, 21), "x" * 300, False)]
        _, kb = ui.card(date(2026, 12, 21), tasks, snooze_until=None, urgent=False, snooze_open=True)
        for row in kb["inline_keyboard"]:
            for b in row:
                self.assertLessEqual(len(b["callback_data"].encode()), 64)

    def test_calendar_from_today_to_month_end(self):
        _, kb = ui.calendar_view(2026, 12, date(2026, 12, 21))
        picks = [b["callback_data"] for row in kb["inline_keyboard"] for b in row if b["callback_data"].startswith("p|")]
        self.assertEqual(picks[0], "p|20261221")
        self.assertEqual(picks[-1], "p|20261231")
        self.assertEqual(len(picks), 11)


class AppFlowTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 21, 9, 0, tzinfo=TZ)
        self.tg, self.sheet = FakeTelegram(), FakeSheet()
        self.app = App(make_cfg(tempfile.mkdtemp()), self.tg, self.sheet, clock=lambda: self.now)
        self.app.sync()

    def cq(self, data, mid):
        return {"callback_query": {"id": "q", "data": data, "message": {"message_id": mid, "chat": {"id": 42}}}}

    def msg(self, text, mid=1):
        return {"message": {"message_id": mid, "text": text, "chat": {"id": 42, "type": "private"}}}

    def test_reminder_once_per_slot_and_only_open_tasks(self):
        self.app.check_reminder()
        self.app.check_reminder()
        self.assertEqual(len(self.tg.sent), 1)
        text = self.tg.sent[0]["text"]
        self.assertIn("watch lesson", text)
        self.assertNotIn("read MBA book", text)  # done tasks are not listed
        self.assertNotIn("morning", text.lower())
        self.assertTrue(self.tg.sent[0]["notify"])
        self.now = datetime(2026, 12, 21, 10, 0, tzinfo=TZ)
        self.app.check_reminder()
        self.assertEqual(len(self.tg.sent), 2)
        self.assertIn(self.tg.sent[0]["id"], self.tg.deleted)  # previous card removed

    def test_toggle_writes_sheet_and_survives_stale_sync(self):
        self.app.check_reminder()
        card = self.tg.sent[-1]
        btn = card["kb"]["inline_keyboard"][0][0]
        self.assertTrue(btn["text"].startswith("\u2b1c"))
        self.app.handle(self.cq(btn["callback_data"], card["id"]))
        self.app.run_job(self.app.jobs.get_nowait())
        self.assertEqual(self.sheet.sets, [(date(2026, 12, 21), 3, "watch lesson", True)])
        self.app.sync()  # CSV still says FALSE for a moment
        self.assertTrue(self.app.tasks_for(date(2026, 12, 21))[0].done)
        self.assertTrue(self.tg.edits[-1]["kb"]["inline_keyboard"][0][0]["text"].startswith("\u2705"))

    def test_tick_in_sheet_updates_card(self):
        self.app.check_reminder()
        self.sheet.csv = SAMPLE.replace("watch lesson,FALSE", "watch lesson,TRUE")
        self.app.sync()
        self.assertTrue(self.tg.edits[-1]["kb"]["inline_keyboard"][0][0]["text"].startswith("\u2705"))

    def test_add_flow_calendar_then_text(self):
        self.app.handle(self.msg("\u2795 Add"))
        cal = self.tg.sent[-1]
        self.app.handle(self.cq("p|20261223", cal["id"]))
        self.assertIn("23.12", self.tg.edits[-1]["text"])
        self.app.handle(self.msg("buy milk\ncall mentor", mid=7))
        self.app.run_job(self.app.jobs.get_nowait())
        self.assertEqual(self.sheet.adds, [(date(2026, 12, 23), ["buy milk", "call mentor"])])
        self.assertIn(7, self.tg.deleted)
        titles = [t.title for t in self.app.tasks_for(date(2026, 12, 23))]
        self.assertEqual(titles, ["buy milk", "call mentor"])

    def test_free_text_then_pick_day(self):
        self.app.handle(self.msg("go to gym", mid=9))
        cal = self.tg.sent[-1]
        self.assertIn("go to gym", cal["text"])
        self.app.handle(self.cq("p|20261222", cal["id"]))
        self.app.run_job(self.app.jobs.get_nowait())
        self.assertEqual(self.sheet.adds, [(date(2026, 12, 22), ["go to gym"])])

    def test_snooze_blocks_then_wakes(self):
        self.app.check_reminder()
        card = self.tg.sent[-1]
        self.app.handle(self.cq("z|60|20261221", card["id"]))
        self.now = datetime(2026, 12, 21, 9, 30, tzinfo=TZ)
        self.app.check_reminder()
        self.assertEqual(len(self.tg.sent), 1)
        self.now = datetime(2026, 12, 21, 10, 0, 30, tzinfo=TZ)
        self.app.check_reminder()
        self.assertEqual(len(self.tg.sent), 2)
        self.now = datetime(2026, 12, 21, 10, 5, tzinfo=TZ)
        self.app.check_reminder()
        self.assertEqual(len(self.tg.sent), 2)

    def test_no_reminders_after_23(self):
        self.now = datetime(2026, 12, 21, 23, 10, tzinfo=TZ)
        self.app.check_reminder()
        self.now = datetime(2026, 12, 21, 23, 40, tzinfo=TZ)
        self.app.check_reminder()
        self.assertEqual(len(self.tg.sent), 1)  # only the 23:00 slot (within grace)

    def test_stranger_ignored(self):
        self.app.handle({"message": {"message_id": 1, "text": "hi", "chat": {"id": 7, "type": "private"}}})
        self.assertEqual(self.tg.sent, [])

    def test_key_stable(self):
        self.assertEqual(task_key("Read  MBA"), task_key("read mba"))


if __name__ == "__main__":
    unittest.main()
