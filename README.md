# Daily Tasks Bot (@dailyroutezzbot)

Telegram to-do bot that reads your Google Sheet:
**A** = date (`21.12`), **B** = task, **C** = checkbox.

- **07:00 → 23:00**: every hour it sends the tasks you haven't finished yet.
- **From 12:00**: if less than 50% is done, it reminds you **every 30 minutes**.
- Stops once everything is ticked, and nothing is sent after 23:00.
- **Tick in Telegram → ticked in the sheet. Tick in the sheet → ticked in Telegram** (within about 30 s).
- **➕**: opens a calendar (today → end of month, › for next month). Pick a day, type the task, and it's written to the sheet.
  You can also just type a task and pick the day afterwards. Put each task on its own line to add several at once.
- **💤**: snooze for 1 h / 2 h / 4 h. You get a reminder as soon as the snooze ends. 🔔 Resume cancels it.
- Only one live message: each new reminder replaces the old one, so the chat stays clean. ‹ › moves between days.
- Messages have no greetings or extra text, only the tasks.
- **Light**: pure Python standard library, no database. Measured at about 20 MB private RAM (32 MB working set).

## 1. One-time: allow the bot to write to the sheet (2 min)

Google doesn't let programs write to a sheet without logging in, even if the link says "Anyone can edit".
A tiny script inside your own sheet does the writing:

1. Open the sheet → **Extensions → Apps Script**.
2. Delete everything there, paste the whole [`apps_script/Code.gs`](apps_script/Code.gs), then press **Save**.
3. **Deploy → New deployment →** ⚙ **Web app**. Set *Execute as*: **Me** and *Who has access*: **Anyone**, then click **Deploy**.
   Approve access (*Advanced → Go to project → Allow*).
4. Copy the **Web app URL** (`https://script.google.com/macros/s/…/exec`) into `.env`:
   ```
   APPS_SCRIPT_URL=https://script.google.com/macros/s/XXXX/exec
   ```

`APPS_SCRIPT_SECRET` in `.env` must match `SECRET` at the top of `Code.gs` (they already match).

## 2. Run

```powershell
pip install -r requirements.txt   # only tzdata, and only on Windows
python -m bot                      # or double-click run_bot.bat
```
Open the bot in Telegram and press **Start**.

Auto-start on Windows login: `.\install_autostart.ps1`

### Linux / VPS (512 MB is plenty)
```bash
python3 -m bot
```
systemd example (`/etc/systemd/system/daily-bot.service`):
```
[Service]
WorkingDirectory=/opt/daily
ExecStart=/usr/bin/python3 -m bot
Restart=always
[Install]
WantedBy=multi-user.target
```

### Render (free)
`render.yaml` is included. Set `TELEGRAM_BOT_TOKEN`, `APPS_SCRIPT_URL` and `APPS_SCRIPT_SECRET` in *Environment*.
Free services go to sleep after 15 min without web traffic. To keep reminders working, point a free uptime pinger
(cron-job.org / UptimeRobot) at `https://<service>.onrender.com/healthz` every 10 min.

> Run only **one** copy of the bot at a time (PC **or** server). Two copies fight over Telegram updates.

## Settings (`.env`)
| Key | Default | Meaning |
|---|---|---|
| `REMIND_FROM` / `REMIND_UNTIL` | `07:00` / `23:00` | Hourly reminder window |
| `URGENT_FROM` / `URGENT_BELOW_PERCENT` | `12:00` / `50` | Switch to every 30 min when below this % done |
| `SHEET_SYNC_SECONDS` | `30` | How often sheet ticks are picked up |
| `OWNER_CHAT_ID` | your id | Only this chat can use the bot |
| `GOOGLE_SHEET_GID` | `1001` | Tab id (`#gid=` in the sheet URL) |

## Tests
```powershell
python -m unittest discover -s tests -v
```
