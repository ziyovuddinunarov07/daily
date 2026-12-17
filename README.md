# Daily Chores Telegram Bot

A Telegram assistant (`@dailyroutezzbot`) connected to your **Google Sheets** daily planner.

## Key Features
- **Live Google Docs / Sheets Sync**: Reads your daily chores directly (`Day`, `Task / Activity`, `Category`, `Done`, or Google Docs daily headings) with automatic retries and SQLite cache fallback.
- **Hourly Accountability Push (`07:00 – 23:00`)**: Sends your daily tasks and progress every hour from `07:00` through `23:00` (`Asia/Tashkent`) with 64 non-repeating tough-love accountability sentences, a 10-block visual progress bar, interactive task checking, 2-hour snooze, and automatic quiet mode as soon as 100% of today's tasks are completed.
- **23:30 Daily Check-In**: Sends an interactive checklist at `23:30` (`Asia/Tashkent` by default) so you can tap buttons (`⬜` ↔ `✅`) to tick off everything you accomplished that day, plus sleep/wake recovery if your PC slept past `23:30`.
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
| `/checkin` | Open the interactive daily check-in checklist |
| `/news` | Open the in-Telegram World News dashboard |
| `/day 4.12` | Inspect or tick chores for any specific date |
| `/stats` | 7-day history, category breakdown, and streak |
| `/sync` | Force refresh from Google Sheets |
| `/settings` | Tune schedule window, check-in time, empty-day alerts, and snooze |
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

## Optional: 2-Way Sync (Tick in Telegram → Updates Google Sheet)
Reading from your Google Sheet works out of the box with no Google credentials. If you also want tapping `✅` in Telegram to check the `Done` box inside Google Sheets:
1. Open your Google Sheet → **Extensions → Apps Script**.
2. Paste `apps_script/Code.gs`, set `SECRET_TOKEN`, and deploy as a **Web app** (*Execute as: Me*, *Who has access: Anyone*).
3. Set `GOOGLE_APPS_SCRIPT_URL` and `GOOGLE_APPS_SCRIPT_SECRET` in `.env` and restart the bot.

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
