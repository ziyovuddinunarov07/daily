"""Bot logic: Telegram <-> Google Sheet, reminders, snooze, add-task flow.

Threads (all tiny):
  main      long-polls Telegram and handles taps/messages
  scheduler syncs the sheet every SHEET_SYNC_SECONDS and fires reminders
  writer    pushes ticks / new tasks to the sheet so taps feel instant
The bot keeps ONE live message (the "card") in the chat and edits it in place.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from datetime import date, datetime

from . import ui
from .schedule import due_slot, in_window, is_urgent, progress
from .sheet import SheetClient, Task, split_titles, task_key
from .telegram import Telegram, TelegramError

log = logging.getLogger("bot")

BTN_TASKS = "\U0001f4cb Tasks"
BTN_ADD = "\u2795 Add"
BTN_SNOOZE = "\U0001f4a4 Snooze"
REPLY_KB = {
    "keyboard": [[{"text": BTN_TASKS}, {"text": BTN_ADD}, {"text": BTN_SNOOZE}]],
    "resize_keyboard": True,
    "is_persistent": True,
}
COMMANDS = [
    {"command": "today", "description": "Today's tasks"},
    {"command": "add", "description": "Add a task"},
    {"command": "snooze", "description": "Pause reminders"},
]
NOT_CONNECTED = (
    "Sheet write-back is not connected yet.\n"
    "Deploy apps_script/Code.gs and put its URL into APPS_SCRIPT_URL in .env."
)
OVERRIDE_TTL = 180  # keep a Telegram tick while the CSV export catches up
PENDING_TTL = 300  # keep a freshly added task visible until the sheet shows it
TICK = 10


class App:
    def __init__(self, cfg, tg: Telegram | None = None, sheet: SheetClient | None = None, clock=None):
        self.cfg = cfg
        self.tg = tg or Telegram(cfg.token)
        self.sheet = sheet or SheetClient(cfg)
        self.clock = clock or (lambda: datetime.now(cfg.tz))
        self.data_lock = threading.RLock()  # tasks / overrides
        self.ui_lock = threading.RLock()  # live message + state
        self.tasks: list[Task] = []
        self.synced = False
        self.overrides: dict[tuple[date, str], list] = {}
        self.pending_adds: list[tuple[Task, float]] = []
        self.jobs: queue.Queue = queue.Queue()
        self.next_sync = 0.0
        self.live_sig = None
        self.stopping = threading.Event()
        self.state = self._load_state()
        if cfg.owner_chat_id:
            self.state["owner"] = cfg.owner_chat_id

    # ------------------------------------------------------------------ state
    def _load_state(self) -> dict:
        state = {"owner": None, "live": None, "pending": None, "snooze_until": None, "last_slot": None}
        try:
            state.update(json.loads(self.cfg.state_file.read_text("utf-8")))
        except FileNotFoundError:
            pass
        except Exception as exc:
            log.warning("State file ignored: %s", exc)
        return state

    def save(self) -> None:
        path = self.cfg.state_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), "utf-8")
        os.replace(tmp, path)

    @property
    def chat(self) -> int | None:
        return self.state.get("owner")

    def now(self) -> datetime:
        return self.clock()

    def today(self) -> date:
        return self.now().date()

    def tasks_for(self, day: date) -> list[Task]:
        with self.data_lock:
            return [t for t in self.tasks if t.day == day]

    def snooze_until(self) -> datetime | None:
        ts = self.state.get("snooze_until")
        if ts and ts > self.now().timestamp():
            return datetime.fromtimestamp(ts, self.cfg.tz)
        return None

    # ------------------------------------------------------------------ sheet sync
    def sync(self) -> bool:
        try:
            fresh = self.sheet.fetch(self.today())
        except Exception as exc:
            log.warning("Sheet read failed: %s", exc)
            return False
        now = time.time()
        with self.data_lock:
            self.overrides = {k: v for k, v in self.overrides.items() if v[1] > now}
            for t in fresh:
                ov = self.overrides.get((t.day, t.key))
                if ov is not None:
                    t.done = ov[0]
            present = {(t.day, t.key) for t in fresh}
            self.pending_adds = [
                (t, exp) for t, exp in self.pending_adds if exp > now and (t.day, t.key) not in present
            ]
            fresh.extend(t for t, _ in self.pending_adds)
            self.tasks = fresh
            self.synced = True
        self.refresh_live()
        return True

    # ------------------------------------------------------------------ live message
    def render_live(self):
        live = self.state["live"]
        day = date.fromisoformat(live["day"])
        if live["mode"] == "cal":
            year, month = live.get("ym") or (self.today().year, self.today().month)
            pending = self.state.get("pending") or {}
            return ui.calendar_view(year, month, self.today(), pending.get("text"))
        if live["mode"] == "prompt":
            return ui.prompt_view(day)
        tasks = self.tasks_for(day)
        return ui.card(
            day,
            tasks,
            snooze_until=self.snooze_until(),
            urgent=is_urgent(self.now(), day, tasks, self.cfg),
            snooze_open=bool(live.get("snooze")),
        )

    @staticmethod
    def _sig(text, kb):
        return text + json.dumps(kb, ensure_ascii=False)

    def _edit(self, message_id: int, text: str, kb: dict) -> bool:
        """False only when the message is gone / not editable."""
        try:
            self.tg.edit(self.chat, message_id, text, kb)
            return True
        except TelegramError as exc:
            desc = exc.description.lower()
            if "not modified" in desc:
                return True
            if "not found" in desc or "can't be edited" in desc or "message_id_invalid" in desc:
                return False
            log.warning("Edit failed: %s", exc.description)
            return True
        except Exception as exc:
            log.warning("Edit failed: %s", exc)
            return True

    def _delete(self, message_id: int | None) -> None:
        if not message_id or not self.chat:
            return
        try:
            self.tg.delete(self.chat, message_id)
        except Exception:
            pass

    def show(self, mode: str, day: date, *, new: bool = False, notify: bool = False, **extra) -> None:
        """Switch the live message to a view: edit it in place, or send a fresh one."""
        if not self.chat:
            return
        with self.ui_lock:
            old = self.state.get("live") or {}
            live = {"id": None if new else old.get("id"), "mode": mode, "day": day.isoformat(), **extra}
            self.state["live"] = live
            text, kb = self.render_live()
            sig = self._sig(text, kb)
            if live["id"] and self._edit(live["id"], text, kb):
                self.live_sig = sig
                self.save()
                return
            try:
                msg = self.tg.send(self.chat, text, kb, notify=notify)
            except Exception as exc:
                log.warning("Send failed: %s", exc)
                self.state["live"] = old or None
                return
            live["id"] = msg["message_id"]
            self.live_sig = sig
            self.save()
            if old.get("id") and old["id"] != live["id"]:
                self._delete(old["id"])

    def refresh_live(self) -> None:
        """Re-render the card if tasks changed (e.g. ticked in the sheet)."""
        with self.ui_lock:
            live = self.state.get("live")
            if not self.chat or not live or not live.get("id") or live["mode"] != "card":
                return
            text, kb = self.render_live()
            sig = self._sig(text, kb)
            if sig == self.live_sig:
                return
            if self._edit(live["id"], text, kb):
                self.live_sig = sig
            else:
                self.state["live"] = None
                self.save()

    # ------------------------------------------------------------------ reminders
    def check_reminder(self) -> None:
        if not self.chat or not self.synced:
            return
        now = self.now()
        snooze_ended = False
        snooze = self.state.get("snooze_until")
        if snooze:
            if now.timestamp() < snooze:
                return
            self.state["snooze_until"] = None
            self.save()
            snooze_ended = True
        done, total = progress(self.tasks_for(now.date()))
        if total == 0 or done == total:
            if snooze_ended:
                self.refresh_live()
            return
        slot = due_slot(now, self.cfg, done, total)
        if snooze_ended:
            # wake-up reminder right when the snooze ends (inside the reminder window)
            if in_window(now, self.cfg):
                self.state["last_slot"] = (slot or now).isoformat()
                self._remind(now.date())
            else:
                self.refresh_live()
            return
        if slot is None or slot.isoformat() == self.state.get("last_slot"):
            return
        self.state["last_slot"] = slot.isoformat()
        self.save()
        self._remind(now.date())

    def _remind(self, day: date) -> None:
        self.sync()  # never nag about something already ticked in the sheet
        done, total = progress(self.tasks_for(day))
        if total and done < total:
            log.info("Reminder %s: %d/%d done", day, done, total)
            self.show("card", day, new=True, notify=True)

    # ------------------------------------------------------------------ writes
    def add_tasks(self, day: date, titles: list[str]) -> str | None:
        """Queue new tasks for the sheet. Returns an error text or None."""
        titles = [t for t in titles if t]
        if not titles:
            return "Empty task"
        if not self.sheet.writable:
            return NOT_CONNECTED
        expires = time.time() + PENDING_TTL
        with self.data_lock:
            for title in titles:
                task = Task(0, day, title, False)
                self.pending_adds.append((task, expires))
                self.tasks.append(task)
        self.jobs.put(("add", day, titles))
        return None

    def run_job(self, job) -> None:
        kind = job[0]
        if kind == "add":
            _, day, titles = job
            keys = {task_key(t) for t in titles}
            try:
                res = self.sheet.add(day, titles)
            except Exception as exc:
                log.warning("Add failed: %s", exc)
                with self.data_lock:
                    drop = [t for t, _ in self.pending_adds if t.day == day and t.key in keys and t.row == 0]
                    self.pending_adds = [(t, e) for t, e in self.pending_adds if t not in drop]
                    self.tasks = [t for t in self.tasks if not any(t is d for d in drop)]
                self.refresh_live()
                self.notify_error(f"Not saved to the sheet: {exc}")
                return
            with self.data_lock:
                for title, row in zip(titles, res.get("rows") or []):
                    for t, _ in self.pending_adds:
                        if t.day == day and t.row == 0 and t.key == task_key(title):
                            t.row = int(row)
                            break
            self.refresh_live()
            self.next_sync = time.time() + 3
        elif kind == "set":
            _, day, row, title, done = job
            key = task_key(title)
            try:
                self.sheet.set_done(day, row, title, done)
            except Exception as exc:
                log.warning("Tick failed: %s", exc)
                with self.data_lock:
                    ov = self.overrides.get((day, key))
                    if ov and ov[0] == done:
                        del self.overrides[(day, key)]
                        for t in self.tasks:
                            if t.day == day and t.key == key:
                                t.done = not done
                self.refresh_live()
                self.notify_error(f"Sheet not updated: {exc}")
                return
            with self.data_lock:
                ov = self.overrides.get((day, key))
                if ov and ov[0] == done:
                    ov[1] = time.time() + OVERRIDE_TTL
            self.next_sync = time.time() + 5

    def notify_error(self, text: str) -> None:
        if self.chat:
            try:
                self.tg.send(self.chat, "\u26a0\ufe0f " + ui.escape(text))
            except Exception:
                pass

    # ------------------------------------------------------------------ Telegram updates
    def handle(self, update: dict) -> None:
        with self.ui_lock:
            if "callback_query" in update:
                self.on_callback(update["callback_query"])
            elif "message" in update:
                self.on_message(update["message"])
            self.save()

    def answer(self, cq: dict, text: str | None = None, alert: bool = False) -> None:
        try:
            self.tg.answer(cq["id"], text, alert)
        except Exception:
            pass

    def on_message(self, m: dict) -> None:
        chat = m.get("chat") or {}
        cid = chat.get("id")
        text = (m.get("text") or "").strip()
        if chat.get("type") != "private":
            return
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        today = self.today()

        if cmd == "/start":
            if not self.chat:
                self.state["owner"] = cid
                log.info("Owner registered: %s", cid)
            if cid != self.chat:
                self.tg.send(cid, "\u26d4 Private bot")
                return
            self.state["pending"] = None
            self.tg.send(cid, "\U0001f7e2 Ready", REPLY_KB, notify=False)
            self.show("card", today, new=True)
            return
        if cid != self.chat:
            return

        if text == BTN_TASKS or cmd in ("/today", "/tasks"):
            self._delete(m["message_id"])
            self.state["pending"] = None
            self.show("card", today, new=True)
        elif text == BTN_ADD or cmd == "/add":
            rest = text[len(cmd):].strip() if cmd else ""
            if rest:
                self.state["pending"] = {"text": rest, "msg": m["message_id"]}
            else:
                self._delete(m["message_id"])
                self.state["pending"] = None
            self.show("cal", today, new=True, ym=[today.year, today.month])
        elif text == BTN_SNOOZE or cmd == "/snooze":
            self._delete(m["message_id"])
            self.show("card", today, new=True, snooze=True)
        elif cmd or not text:
            return
        else:
            pending = self.state.get("pending") or {}
            if pending.get("day"):
                day = date.fromisoformat(pending["day"])
                error = self.add_tasks(day, split_titles(text))
                if error:
                    self.notify_error(error)
                    return
                self.state["pending"] = None
                self._delete(m["message_id"])
                live = self.state.get("live") or {}
                self.show("card", day, new=live.get("mode") != "prompt")
            else:
                self.state["pending"] = {"text": text, "msg": m["message_id"]}
                self.show("cal", today, new=True, ym=[today.year, today.month])

    def on_callback(self, cq: dict) -> None:
        msg = cq.get("message") or {}
        cid = (msg.get("chat") or {}).get("id")
        if not self.chat or cid != self.chat:
            self.answer(cq)
            return
        kind, *args = (cq.get("data") or "n").split("|")
        self._adopt(msg.get("message_id"))
        live = self.state["live"]
        live_day = date.fromisoformat(live["day"])

        if kind == "t":
            self.toggle(cq, ui.parse_dkey(args[0]), int(args[1]), args[2])
        elif kind == "v":
            self.state["pending"] = None
            self.answer(cq)
            self.show("card", ui.parse_dkey(args[0]))
        elif kind == "s":
            self.answer(cq)
            self.show("card", ui.parse_dkey(args[0]), snooze=True)
        elif kind == "z":
            self.snooze(cq, int(args[0]), ui.parse_dkey(args[1]))
        elif kind == "a":
            pending = self.state.get("pending") or {}
            if not pending.get("text"):
                self.state["pending"] = None
            self.answer(cq)
            today = self.today()
            self.show("cal", ui.parse_dkey(args[0]), ym=[today.year, today.month])
        elif kind == "c":
            self.answer(cq)
            self.show("cal", live_day, ym=[int(args[0][:4]), int(args[0][4:])])
        elif kind == "p":
            self.pick(cq, ui.parse_dkey(args[0]))
        elif kind == "x":
            self.state["pending"] = None
            self.answer(cq)
            self.show("card", live_day)
        else:
            self.answer(cq)

    def _adopt(self, message_id: int | None) -> None:
        """A tap on an older bot message makes it the live message."""
        live = self.state.get("live") or {}
        if message_id and live.get("id") != message_id:
            self._delete(live.get("id"))
            self.state["live"] = {"id": message_id, "mode": "card", "day": self.today().isoformat()}
            self.live_sig = None
        elif not live:
            self.state["live"] = {"id": message_id, "mode": "card", "day": self.today().isoformat()}

    def toggle(self, cq: dict, day: date, row: int, key: str) -> None:
        if not self.sheet.writable:
            self.answer(cq, NOT_CONNECTED, alert=True)
            return
        job = None
        with self.data_lock:
            same = [t for t in self.tasks if t.day == day and t.key == key]
            task = next((t for t in same if t.row == row), same[0] if same else None)
            if task:
                task.done = not task.done
                self.overrides[(day, key)] = [task.done, time.time() + OVERRIDE_TTL]
                job = ("set", day, task.row, task.title, task.done)
        if not job:
            self.answer(cq, "Task changed in the sheet \u2014 refreshed")
            self.show("card", day)
            return
        self.answer(cq)
        self.jobs.put(job)
        self.show("card", day)

    def snooze(self, cq: dict, minutes: int, day: date) -> None:
        if minutes > 0:
            until = self.now().timestamp() + minutes * 60
            self.state["snooze_until"] = until
            self.answer(cq, f"\U0001f4a4 Until {datetime.fromtimestamp(until, self.cfg.tz):%H:%M}")
        else:
            self.state["snooze_until"] = None
            self.answer(cq, "\U0001f514 Reminders on")
        self.show("card", day)

    def pick(self, cq: dict, day: date) -> None:
        pending = self.state.get("pending") or {}
        if pending.get("text"):
            error = self.add_tasks(day, split_titles(pending["text"]))
            if error:
                self.answer(cq, error, alert=True)
                return
            self.answer(cq)
            self.state["pending"] = None
            self._delete(pending.get("msg"))
            self.show("card", day)
        else:
            self.state["pending"] = {"day": day.isoformat()}
            self.answer(cq)
            self.show("prompt", day)

    # ------------------------------------------------------------------ loops
    def scheduler_loop(self) -> None:
        while not self.stopping.is_set():
            try:
                if time.time() >= self.next_sync:
                    self.next_sync = time.time() + self.cfg.sync_seconds
                    self.sync()
                with self.ui_lock:
                    self.check_reminder()
            except Exception:
                log.exception("Scheduler error")
            self.stopping.wait(TICK)

    def writer_loop(self) -> None:
        while not self.stopping.is_set():
            try:
                job = self.jobs.get(timeout=5)
            except queue.Empty:
                continue
            try:
                self.run_job(job)
            except Exception:
                log.exception("Write job failed")

    def poll_loop(self) -> None:
        offset = None
        backoff = 1
        while not self.stopping.is_set():
            try:
                updates = self.tg.call(
                    "getUpdates",
                    _timeout=65,
                    timeout=50,
                    offset=offset,
                    allowed_updates=["message", "callback_query"],
                )
                backoff = 1
            except TelegramError as exc:
                if exc.code == 409:
                    log.error("Another copy of this bot is running with the same token")
                    time.sleep(15)
                else:
                    log.warning("Telegram error: %s", exc)
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 60)
                continue
            except Exception as exc:
                log.warning("Network error: %s", exc)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self.handle(update)
                except Exception:
                    log.exception("Update failed")

    def run(self) -> None:
        delay = 2
        while True:
            try:
                me = self.tg.call("getMe")
                break
            except TelegramError as exc:
                if exc.code == 401:
                    raise SystemExit("Telegram rejected the bot token") from None
                log.warning("Telegram not reachable (%s), retrying", exc)
            except Exception as exc:
                log.warning("Telegram not reachable (%s), retrying", exc)
            time.sleep(delay)
            delay = min(delay * 2, 60)
        log.info("Connected as @%s", me.get("username"))
        for method, params in (("deleteWebhook", {}), ("setMyCommands", {"commands": COMMANDS})):
            try:
                self.tg.call(method, **params)
            except Exception as exc:
                log.warning("%s failed: %s", method, exc)
        if not self.sheet.writable:
            log.warning("APPS_SCRIPT_URL not set: ticks/new tasks will NOT be written to the sheet")
        if not self.chat:
            log.warning("No owner yet: open the bot in Telegram and press Start")
        self.next_sync = time.time() + self.cfg.sync_seconds
        self.sync()
        threading.Thread(target=self.writer_loop, name="writer", daemon=True).start()
        threading.Thread(target=self.scheduler_loop, name="scheduler", daemon=True).start()
        try:
            self.poll_loop()
        finally:
            self.stopping.set()
