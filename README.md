# Daily Chores Telegram Bot

A Telegram assistant (`@dailyroutezzbot`) connected to your **Google Sheets** daily planner.

## Key Features
- **2-Way Google Sheets Sync**: Reads your daily chores directly (`Day`, `Task / Activity`, `Category`, `Done`) and writes checkbox ticks (`🟢` / `🔸`) and newly added chores back to Google Sheets automatically via Apps Script.
- **➕ Quick Add Chore**: Add one or multiple chores for today, tomorrow, or any date right from Telegram (`➕ Add Chore` button or `/add`), synced straight into your Google Sheet with a real tickable checkbox.
- **Hourly Accountability Push (`07:00 – 23:00`)**: Sends your daily tasks and progress every hour from `07:00` through `23:00` (`Asia/Tashkent`) with 64 non-repeating tough-love accountability sentences, a 10-block visual progress bar, interactive task checking, 2-hour snooze, and automatic quiet mode as soon as 100% of today's tasks are completed.
- **23:30 Daily Check-In**: Sends a clean interactive checklist at `23:30` (`Asia/Tashkent` by default) so you can tap buttons (`🔸` ↔ `🟢`) to mark everything you accomplished that day, plus sleep/wake recovery if your PC slept past `23:30`.
- **📰 International World News Dashboard**: Read verified international news (`Breaking News`, `Latest News`, `Top World News`, `Economy & Finance`, `Business & Markets`, `Wars & Conflicts`, `Politics & Government`, `Sports`, `Technology & AI`, `Science & Innovation`) with 3–5 sentence summaries, `Asia/Tashkent` publication timestamps, pagination, and SQLite caching directly inside Telegram — zero external browser redirects.
- **Smart State Preservation**: Ticks made in Telegram persist across sheet syncs while still picking up manual checkbox changes you make in Google Sheets.
- **Analytics & Streaks**: `/stats` displays your current productive streak, 7-day completion breakdown, and category performance.
- **Full Self-Serve Settings**: Toggle hourly reminders, active hours window (`07–23`, `08–22`, `09–21`, `24/7`), check-in time, empty-day alert behavior, and 2-hour snooze directly from Telegram (`/settings`).

## Quick Start

1. Verify `.env` contains your `TELEGRAM_BOT_TOKEN` and `GOOGLE_SHEET_URL`.
2. Start the bot:
   - Double-click **`run_bot.bat`**, or run in terminal:
     ```powershell
     python -m bot.main
     ```
3. Open **@dailyroutezzbot** in Telegram and press **Start** (`/start`).
   - Your Telegram Chat ID is shown on `/start` and in `/settings`.
   - *(Recommended for privacy)* Put your numeric Chat ID into `ALLOWED_CHAT_IDS=` inside `.env` and restart the bot so only you can access your tasks.

## Telegram Commands
| Command | Action |
|---|---|
| `/start` | Welcome dashboard, live sheet status, and preview buttons |
| `/today` | View & tick today's chores interactively |
| `/add` | Add one or multiple chores (e.g. `/add Read MBA book` or `/add 19.12 Call mentor`) |
| `/checkin` | Open the interactive daily check-in checklist |
| `/news` | Open the in-Telegram World News dashboard |
| `/day 18.12` | Inspect, tick, or add chores for any specific date |
| `/stats` | 7-day history, category breakdown, and streak |
| `/sync` | Force refresh from Google Sheets |
| `/connect` | Link your Google Apps Script Web App URL for 2-way Google Sheet write-back |
| `/settings` | Tune schedule window, check-in time, 2-way sheet sync, and snooze |
| `/help` | Quick reference guide |

## World News Setup (World News API + Built-in RSS Fallback)
1. **Primary Provider (Recommended when you have an API key)**: Create a free account at [worldnewsapi.com](https://worldnewsapi.com/) and copy your API key from the console dashboard.
2. Add your key to `.env` (and Render Environment Variables if deployed on Render):
   ```ini
   NEWS_API_KEY=YOUR_NEW_API_KEY_HERE
   NEWS_PROVIDER=worldnews
   NEWS_LANGUAGE=en
   NEWS_ARTICLES_PER_PAGE=5
   NEWS_CACHE_MINUTES=15
   ```
   *(If `NEWS_API_KEY` is omitted or the daily free API quota is reached, the bot automatically falls back to live international RSS feeds from BBC World, The Guardian, Al Jazeera, NYTimes, CNBC, Ars Technica, ScienceDaily, and ESPN.)*
3. Restart the bot and press **📰 News** (or `/news`) in Telegram.

## Optional: Auto-Start on Windows Login
Run from PowerShell inside this folder:
```powershell
.\install_autostart.ps1
Start-ScheduledTask -TaskName "DailyChoresTelegramBot"
```

## 2-Way Sync Setup (Tick & Add Chores in Telegram → Updates Google Sheet Automatically)

### Option A — Google Service Account (Recommended for Render)
1. In Google Cloud Console, enable the **Google Sheets API** and create a **Service Account** JSON key.
2. Share your Google Sheet (`gid=1001`) with the Service Account's `client_email` as **Editor**.
3. Set `GOOGLE_SERVICE_ACCOUNT_JSON` (raw JSON string or base64-encoded JSON) and `GOOGLE_SHEET_GID=1001` in Render Environment Variables (or `.env` / `GOOGLE_SERVICE_ACCOUNT_FILE` locally).

### Option B — Google Apps Script Web App
1. Open your Google Sheet → **Extensions → Apps Script**.
2. Replace the editor code with `apps_script/Code.gs` and press **Save**.
3. Click **Deploy → New deployment → Web app** (*Execute as: Me*, *Who has access: Anyone*) and copy the `https://script.google.com/macros/s/.../exec` URL.
4. Connect via `/connect https://script.google.com/macros/s/.../exec` in Telegram **and** set `GOOGLE_APPS_SCRIPT_URL` in Render → **Environment** (or set `RENDER_API_KEY` on Render so `/connect` updates Render Environment Variables automatically across restarts).

## Deploying on Render (Web Service)
When deployed as a Render **Web Service**, Render sets `PORT` automatically and expects an open HTTP port. The bot detects `PORT` and starts a lightweight health-check server on `0.0.0.0:$PORT` (`/`, `/health`, `/healthz`) alongside Telegram polling.

1. **Build Command**: `pip install -r requirements.txt`
2. **Start Command**: `python -m bot.main`
3. **Health Check Path**: `/healthz`
4. **Environment Variables** (in Render Dashboard → *Environment*):
   - `TELEGRAM_BOT_TOKEN`
   - `GOOGLE_SHEET_URL`
   - `ALLOWED_CHAT_IDS` *(strongly recommended on Render: pre-registers your Chat ID on container restarts so hourly & `23:30` alerts continue automatically after deploys)*
   - `TIMEZONE` (`Asia/Tashkent`) and `CHECKIN_TIME` (`23:30`)
5. **Render Free Tier Note**: Free Web Services spin down after 15 minutes without inbound HTTP requests. Add a free uptime monitor (such as UptimeRobot or cron-job.org) pinging `https://<your-service>.onrender.com/healthz` every 5–10 minutes to keep scheduled alerts active 24/7, and stop any local `run_bot.bat` process so only one instance polls Telegram at a time.

## Running Tests
```powershell
python -W error -m unittest discover -s tests -v
```
