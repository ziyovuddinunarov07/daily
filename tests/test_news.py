"""Comprehensive unit and handler tests for the World News feature."""

from __future__ import annotations

from datetime import datetime, timezone
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx

from bot.config import Config
from bot.formatter import format_news_dashboard, format_news_feed
from bot.handlers.news import cmd_news, on_news_callback
from bot.keyboards import (
    BTN_NEWS,
    NewsCb,
    main_reply_keyboard,
    news_dashboard_keyboard,
    news_feed_keyboard,
)
from bot.models import SheetTask
from bot.news import (
    NEWS_CATEGORIES,
    NewsService,
    extract_publisher_info,
    synthesize_neutral_summary,
)
from bot.storage import Storage


def _build_worldnews_article(
    idx: int,
    *,
    title: str | None = None,
    domain: str = "reuters.com",
    pub_date: str = "2026-12-17 06:30:00",
    summary: str | None = None,
    text: str | None = None,
) -> dict:
    headline = title or (
        f"Global Central Banks Coordinate Cross-Border Liquidity Framework Step {idx}"
    )
    art_summary = (
        summary
        if summary is not None
        else (
            f"Monetary policymakers from major economies announced coordinated settlement measure {idx} "
            f"to stabilize international currency markets during year-end trading."
        )
    )
    art_text = (
        text
        if text is not None
        else (
            f"{art_summary} Officials meeting in Basel confirmed that the facility will support "
            f"cross-border clearing across European, Asian, and North American financial hubs. "
            f"Market analysts noted that sovereign bond yields remained steady following the communiqué. "
            f"Finance ministries are scheduled to review implementation benchmarks in the first quarter. "
            f"Sign up for our daily newsletter and click here to read more!"
        )
    )
    return {
        "id": 90000 + idx,
        "title": headline,
        "summary": art_summary,
        "text": art_text,
        "url": f"https://www.{domain}/world/story-{idx}",
        "image": None if idx % 2 == 0 else f"https://www.{domain}/img-{idx}.jpg",
        "publish_date": pub_date,
        "category": "business",
        "language": "en",
    }


class FakeTelegramMessage:
    def __init__(self, chat_id: int = 777) -> None:
        self.chat = SimpleNamespace(id=chat_id)
        self.from_user = SimpleNamespace(id=chat_id, first_name="Ziyo", username="ziyo")
        self.answered: list[dict] = []
        self.edited: list[dict] = []
        self.current_text: str = ""
        self.current_markup: object = None

    async def answer(
        self,
        text: str,
        reply_markup: object = None,
        disable_web_page_preview: bool = True,
    ) -> None:
        self.current_text = text
        self.current_markup = reply_markup
        self.answered.append(
            {
                "text": text,
                "reply_markup": reply_markup,
                "disable_web_page_preview": disable_web_page_preview,
            }
        )

    async def edit_text(
        self,
        text: str,
        reply_markup: object = None,
        disable_web_page_preview: bool = True,
    ) -> None:
        self.current_text = text
        self.current_markup = reply_markup
        self.edited.append(
            {
                "text": text,
                "reply_markup": reply_markup,
                "disable_web_page_preview": disable_web_page_preview,
            }
        )


class FakeCallbackQuery:
    def __init__(self, message: FakeTelegramMessage) -> None:
        self.message = message
        self.from_user = message.from_user
        self.toasts: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.toasts.append((text, show_alert))


class FakeSheetsClient:
    async def fetch_all_tasks(self, reference_date, *, force: bool = False) -> list[SheetTask]:
        return [SheetTask(reference_date, 2, "Read 10 pages MBA", "Learning", False)]


class WorldNewsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tz = ZoneInfo("Asia/Tashkent")
        self.db_path = Path(self._tmp.name) / "news_test.sqlite3"
        self.storage = Storage(self.db_path, self.tz)
        self.storage.upsert_user(777, username="ziyo", first_name="Ziyo")
        self.secret_key = "wn_super_secret_key_998877"
        self.config = Config(
            bot_token="123:test",
            sheet_url="https://docs.google.com/spreadsheets/d/12345678901234567890/edit",
            sheet_id="12345678901234567890",
            sheet_gid=None,
            timezone_name="Asia/Tashkent",
            tz=self.tz,
            checkin_hour=23,
            checkin_minute=30,
            database_path=self.db_path,
            allowed_chat_ids=frozenset(),
            telegram_proxy=None,
            force_ipv4=True,
            apps_script_url=None,
            apps_script_secret=None,
            log_level="INFO",
            news_api_key=self.secret_key,
            news_provider="worldnews",
            news_language="en",
            news_articles_per_page=5,
            news_cache_minutes=15,
        )
        self.now_utc = datetime(2026, 12, 17, 8, 30, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.storage.close()
        self._tmp.cleanup()

    def test_main_menu_and_news_keyboards_have_no_external_urls(self) -> None:
        reply_kb = main_reply_keyboard()
        button_texts = [btn.text for row in reply_kb.keyboard for btn in row]
        self.assertIn(BTN_NEWS, button_texts)

        dash_kb = news_dashboard_keyboard()
        dash_labels = [btn.text for row in dash_kb.inline_keyboard for btn in row]
        expected_labels = [
            "🔥 Breaking News",
            "📰 Latest News",
            "🌍 Top World News",
            "💰 Economy & Finance",
            "💼 Business & Markets",
            "⚔️ Wars & Conflicts",
            "🏛 Politics & Government",
            "⚽ Sports",
            "🤖 Technology & Artificial Intelligence",
            "🔬 Science & Innovation",
            "🔄 Refresh",
            "🏠 Back to Main Menu",
        ]
        for label in expected_labels:
            self.assertIn(label, dash_labels)

        for kb in (dash_kb, news_feed_keyboard("economy", page=2, total_pages=4)):
            for row in kb.inline_keyboard:
                for btn in row:
                    self.assertIsNone(btn.url)
                    self.assertIsNone(btn.web_app)
                    self.assertIsNotNone(btn.callback_data)
                    assert btn.callback_data is not None
                    self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

    def test_summary_synthesizer_produces_3_to_5_clean_sentences_without_links(self) -> None:
        raw_summary = (
            "LONDON (Reuters) - European aviation regulators approved new hydrogen propulsion "
            "safety standards on Thursday following two years of flight trials."
        )
        raw_text = (
            "LONDON (Reuters) - European aviation regulators approved new hydrogen propulsion "
            "safety standards on Thursday following two years of flight trials. "
            "The framework establishes certification rules for fuel storage, thermal monitoring, "
            "and regional aircraft engines across member states. "
            "Manufacturers including Airbus said the decision provides regulatory certainty ahead "
            "of commercial regional deployments planned for the next decade. "
            "Independent safety auditors noted that ground refueling protocols will undergo a separate "
            "review next spring at https://example.com/report. "
            "Subscribe to our daily newsletter for more updates! Click here to read more."
        )
        summary = synthesize_neutral_summary(
            title="European Regulators Approve Hydrogen Aircraft Safety Standards",
            raw_summary=raw_summary,
            raw_text=raw_text,
        )
        self.assertNotIn("http", summary.lower())
        self.assertNotIn("subscribe", summary.lower())
        self.assertNotIn("click here", summary.lower())
        self.assertNotIn("LONDON (Reuters)", summary)
        sentence_endings = [s for s in summary.split(". ") if s.strip()]
        self.assertGreaterEqual(len(sentence_endings), 3)
        self.assertLessEqual(len(sentence_endings), 5)

    def test_publisher_extraction_and_blocklist(self) -> None:
        name, tier, blocked = extract_publisher_info("https://www.reuters.com/markets/europe/story")
        self.assertEqual(name, "Reuters")
        self.assertEqual(tier, 2)
        self.assertFalse(blocked)

        _, _, is_tabloid_blocked = extract_publisher_info("https://www.dailymail.co.uk/news/story")
        self.assertTrue(is_tabloid_blocked)

    async def test_all_ten_categories_retrieve_deduplicate_and_cache(self) -> None:
        request_log: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            request_log.append(request)
            # Ensure API key is sent in header, NEVER leaked in query URL
            self.assertEqual(request.headers.get("x-api-key"), self.secret_key)
            self.assertNotIn(self.secret_key, str(request.url))

            if request.url.path == "/top-news":
                return httpx.Response(
                    200,
                    json={
                        "top_news": [
                            {
                                "news": [
                                    _build_worldnews_article(
                                        1,
                                        title="UN Security Council Passes Emergency Maritime Ceasefire Resolution",
                                        domain="reuters.com",
                                        pub_date="2026-12-17 07:00:00",
                                    ),
                                    _build_worldnews_article(
                                        2,
                                        title="UN Security Council approves emergency maritime ceasefire resolution",
                                        domain="bbc.com",
                                        pub_date="2026-12-17 06:55:00",
                                    ),
                                ]
                            },
                            {
                                # Old news (>18h) must NOT appear as breaking news
                                "news": [
                                    _build_worldnews_article(
                                        99,
                                        title="Old Diplomatic Briefing From Last Week Should Be Filtered Out",
                                        domain="apnews.com",
                                        pub_date="2026-12-10 05:00:00",
                                    )
                                ]
                            },
                        ]
                    },
                )

            # /search-news: include 12 distinct international stories + 1 duplicate from another URL + 1 clickbait item
            distinct_headlines = [
                "European Central Bank Signals Cautious Inflation Outlook Across Eurozone Markets",
                "United Nations Envoys Reconvene Diplomatic Ceasefire Talks Along Northern Border",
                "Parliamentary Coalition Passes Landmark Fiscal Budget Reform Package After Debate",
                "Champions League Quarterfinal Draw Sets Blockbuster European Football Clash",
                "Semiconductor Consortium Unveils Next-Generation Artificial Intelligence Chip Node",
                "NASA Deep Space Observatory Detects Organic Molecules Around Distant Exoplanet",
                "Asian Export Hubs Report Resilient Maritime Trade Volume Growth This Quarter",
                "International Monetary Fund Updates Global Sovereign Debt Sustainability Forecast",
                "Defense Ministers Approve Joint Naval Security Patrols Across Strategic Strait",
                "Supreme Court Reviews Constitutional Challenge Over National Election Schedule",
                "OpenAI And Cloud Partners Expand Enterprise Reasoning Software Infrastructure",
                "Quantum Physics Laboratory Demonstrates Fault-Tolerant Qubit Error Correction",
            ]
            items = [
                _build_worldnews_article(
                    i,
                    title=headline,
                    domain="reuters.com" if i % 2 == 0 else "bbc.com",
                    pub_date=f"2026-12-17 0{min(8, i % 9)}:{10 + i:02d}:00",
                )
                for i, headline in enumerate(distinct_headlines, start=1)
            ]
            # Near-duplicate of item 1 from another domain
            items.append(
                _build_worldnews_article(
                    501,
                    title="European Central Bank signals cautious inflation outlook for Eurozone markets",
                    domain="aljazeera.com",
                    pub_date="2026-12-17 01:05:00",
                )
            )
            # Clickbait item that must be rejected
            items.append(
                _build_worldnews_article(
                    502,
                    title="You Won't Believe This Shocking Trick Doctors Hate!!",
                    domain="unknownblog.org",
                    pub_date="2026-12-17 08:00:00",
                )
            )
            return httpx.Response(200, json={"available": len(items), "news": items})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        service = NewsService(
            api_key=self.secret_key,
            storage=self.storage,
            provider="worldnews",
            language="en",
            cache_minutes=15,
            http_client=client,
        )
        try:
            for cat_key in NEWS_CATEGORIES:
                feed = await service.get_category_feed(cat_key, now_utc=self.now_utc)
                self.assertIsNone(feed.error_kind, f"Unexpected error on {cat_key}")
                self.assertGreater(len(feed.articles), 0, f"No articles for {cat_key}")
                for art in feed.articles:
                    self.assertNotIn("Shocking Trick", art.title)
                    self.assertNotIn("Old Diplomatic Briefing", art.title)

            # Verify duplicate story 501 was merged into story 1 (12 unique stories, not 13)
            econ_count_before = len(request_log)
            cached_econ = await service.get_category_feed("economy", now_utc=self.now_utc)
            self.assertTrue(cached_econ.from_cache)
            self.assertEqual(len(cached_econ.articles), 12)
            # Opening cached category / paginating makes ZERO additional HTTP requests
            self.assertEqual(len(request_log), econ_count_before)

            # Verify Breaking News included multi-source corroboration and rejected old news
            breaking_feed = await service.get_category_feed("breaking", now_utc=self.now_utc)
            top_breaking = breaking_feed.articles[0]
            self.assertIn("UN Security Council", top_breaking.title)
            self.assertIn("BBC News", top_breaking.corroborated_sources)
            self.assertIn("BBC News", top_breaking.summary)

            # Verify formatting & Asia/Tashkent UTC+5 timestamp (07:00 UTC -> 12:00 UTC+5)
            rendered, page, total_pages, _ = format_news_feed(
                breaking_feed,
                page=1,
                per_page=5,
                tz=self.tz,
                tz_name="Asia/Tashkent",
            )
            self.assertEqual(page, 1)
            self.assertGreaterEqual(total_pages, 1)
            self.assertIn("17 Dec 2026, 12:00 (UTC+5)", rendered)
            self.assertIn("🌍 <b>Category:</b>", rendered)
            self.assertIn("📅 <b>Published:</b>", rendered)
            self.assertIn("📰 <b>Source:</b> Reuters", rendered)
            self.assertIn("📝 <b>Summary:</b>", rendered)
            self.assertNotIn("http://", rendered)
            self.assertNotIn("https://", rendered)
            self.assertNotIn("━", rendered)
            self.assertLess(len(rendered), 4096)
        finally:
            await client.aclose()

    async def test_telegram_navigation_pagination_refresh_and_back_to_main_menu(self) -> None:
        api_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal api_calls
            api_calls += 1
            tech_headlines = [
                "Nvidia Unveils High-Bandwidth Optical Interconnect For AI Data Centers",
                "OpenAI Releases Enterprise Safety Evaluation Suite For Reasoning Models",
                "Google DeepMind Publishes Protein Folding Computing Benchmark Update",
                "Microsoft Expands Sovereign Cloud Infrastructure Across Nordic Region",
                "Apple Introduces On-Device Neural Silicon Architecture For Mobile Apps",
                "European Robotics Startup Secures Funding For Autonomous Warehouse Systems",
                "TSMC Accelerates Two-Nanometer Wafer Production Ramp In Taiwan Facilities",
                "Cybersecurity Researchers Patch Critical Zero-Day Vulnerability In Linux Kernel",
                "Anthropic Details Constitutional Guardrails For Multi-Agent Software Workflows",
                "Samsung Electronics Announces Low-Power Memory Modules For Edge AI Devices",
                "MIT Engineers Demonstrate Photonic Processor For Machine Learning Workloads",
            ]
            from datetime import timedelta

            base_utc = datetime.now(timezone.utc)
            items = [
                _build_worldnews_article(
                    i,
                    title=headline,
                    domain="techcrunch.com" if i % 2 else "arstechnica.com",
                    pub_date=(base_utc - timedelta(minutes=i * 8)).strftime("%Y-%m-%d %H:%M:%S"),
                )
                for i, headline in enumerate(tech_headlines, start=1)
            ]
            return httpx.Response(200, json={"available": 11, "news": items})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        service = NewsService(
            api_key=self.secret_key,
            storage=self.storage,
            http_client=client,
        )
        sheets = FakeSheetsClient()

        try:
            msg = FakeTelegramMessage(chat_id=777)
            # 1. User presses "📰 News" in main menu
            await cmd_news(msg, self.config)  # type: ignore[arg-type]
            self.assertEqual(len(msg.answered), 1)
            self.assertIn("WORLD NEWS DASHBOARD", msg.current_text)

            # 2. User selects "🤖 Technology & Artificial Intelligence" (page 1)
            cb = FakeCallbackQuery(msg)
            await on_news_callback(
                cb,  # type: ignore[arg-type]
                NewsCb(act="cat", cat="tech", p=1),
                self.config,
                self.storage,
                sheets,  # type: ignore[arg-type]
                service,
            )
            self.assertEqual(api_calls, 1)
            self.assertIn("TECHNOLOGY &amp; ARTIFICIAL INTELLIGENCE", msg.current_text)
            self.assertIn("Page 1/3", msg.current_text)
            self.assertIn("1. 📰", msg.current_text)

            # 3. User clicks "Next ➡️" (page 2) -> edits message in-place with ZERO new API calls
            await on_news_callback(
                cb,  # type: ignore[arg-type]
                NewsCb(act="page", cat="tech", p=2),
                self.config,
                self.storage,
                sheets,  # type: ignore[arg-type]
                service,
            )
            self.assertEqual(api_calls, 1)
            self.assertIn("Page 2/3", msg.current_text)
            self.assertIn("6. 📰", msg.current_text)

            # 4. User clicks "🔄 Refresh News" -> rotates unseen page-3 articles onto page 1
            page1_before_refresh = msg.edited[0]["text"]
            await on_news_callback(
                cb,  # type: ignore[arg-type]
                NewsCb(act="ref", cat="tech", p=1),
                self.config,
                self.storage,
                sheets,  # type: ignore[arg-type]
                service,
            )
            self.assertIn("Page 1/3", msg.current_text)
            self.assertNotEqual(msg.current_text, page1_before_refresh)

            # 5. User clicks "📰 Categories" -> returns to News Dashboard
            await on_news_callback(
                cb,  # type: ignore[arg-type]
                NewsCb(act="menu"),
                self.config,
                self.storage,
                sheets,  # type: ignore[arg-type]
                service,
            )
            self.assertIn("WORLD NEWS DASHBOARD", msg.current_text)

            # 6. User clicks "🔙 Back to Main Menu" -> returns to Main Menu dashboard seamlessly
            await on_news_callback(
                cb,  # type: ignore[arg-type]
                NewsCb(act="home"),
                self.config,
                self.storage,
                sheets,  # type: ignore[arg-type]
                service,
            )
            self.assertIn("Welcome, Ziyo!", msg.current_text)
            self.assertIn("Read 10 pages MBA", " ".join([t.title for t in self.storage.get_day_tasks(777, datetime.now(self.tz).date())]))
        finally:
            await client.aclose()

    async def test_empty_news_and_api_errors_never_crash_or_expose_api_key(self) -> None:
        # 1. Empty results -> shows exact required message
        empty_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"news": []}))
        )
        empty_service = NewsService(
            api_key=self.secret_key,
            storage=self.storage,
            http_client=empty_client,
        )
        try:
            empty_feed = await empty_service.get_category_feed("science", now_utc=self.now_utc)
            rendered_empty, _, _, _ = format_news_feed(
                empty_feed, page=1, per_page=5, tz=self.tz, tz_name="Asia/Tashkent"
            )
            self.assertIn(
                "📭 No news is available right now. Please try again later.",
                rendered_empty,
            )
        finally:
            await empty_client.aclose()

        # 2. Daily quota / rate limit (402 / 429) without cache -> friendly notice, no crash, no key leak
        quota_client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(402, json={"message": f"Quota exhausted for {self.secret_key}"})
            )
        )
        quota_service = NewsService(
            api_key=self.secret_key,
            storage=self.storage,
            http_client=quota_client,
        )
        try:
            quota_feed = await quota_service.get_category_feed("sports", now_utc=self.now_utc)
            self.assertEqual(quota_feed.error_kind, "rate_limit")
            rendered_quota, _, _, _ = format_news_feed(
                quota_feed, page=1, per_page=5, tz=self.tz, tz_name="Asia/Tashkent"
            )
            self.assertIn("API Quota Reached", rendered_quota)
            self.assertNotIn(self.secret_key, rendered_quota)
        finally:
            await quota_client.aclose()

        # 3. Server error (503) -> clean error screen with Refresh button
        err_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(503, text="Service Unavailable"))
        )
        err_service = NewsService(
            api_key=self.secret_key,
            storage=self.storage,
            http_client=err_client,
        )
        try:
            err_feed = await err_service.get_category_feed("politics", now_utc=self.now_utc)
            self.assertEqual(err_feed.error_kind, "api_error")
            rendered_err, _, _, _ = format_news_feed(
                err_feed, page=1, per_page=5, tz=self.tz, tz_name="Asia/Tashkent"
            )
            self.assertIn("Temporarily Unavailable", rendered_err)
            self.assertIn("Refresh News", rendered_err)
            self.assertNotIn(self.secret_key, rendered_err)
        finally:
            await err_client.aclose()

        # 4. Missing API key with fallback disabled -> helpful setup guide without crashing
        no_key_service = NewsService(
            api_key=None, storage=self.storage, enable_rss_fallback=False
        )
        missing_feed = await no_key_service.get_category_feed("world", now_utc=self.now_utc)
        self.assertEqual(missing_feed.error_kind, "missing_key")
        rendered_missing, _, _, _ = format_news_feed(
            missing_feed, page=1, per_page=5, tz=self.tz, tz_name="Asia/Tashkent"
        )
        self.assertIn("NEWS_API_KEY", rendered_missing)
        dash_text = format_news_dashboard(tz_name="Asia/Tashkent", language="en")
        self.assertIn("Asia/Tashkent", dash_text)
        self.assertNotIn("━", dash_text)
        self.assertNotIn("━", rendered_missing)

    async def test_keyless_rss_fallback_and_conflict_verification_framing(self) -> None:
        rss_payload = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel>
            <title>International World Feed</title>
            <item>
              <title>Regional Envoys Report Unconfirmed Border Ceasefire Claims Amid Talks</title>
              <link>https://www.theguardian.com/world/2026/dec/17/border-ceasefire-talks</link>
              <pubDate>Thu, 17 Dec 2026 07:15:00 GMT</pubDate>
              <description><![CDATA[<p>Diplomatic mediators convened emergency talks in Geneva on Thursday after rival commanders allegedly exchanged artillery fire near the northern crossing.</p><p>Defense ministries issued competing statements that could not be independently verified by international monitors on the ground.</p><p>United Nations officials urged restraint to protect humanitarian supply corridors serving displaced civilians.</p>]]></description>
            </item>
            <item>
              <title>Global Central Banks Signal Coordinated Monetary Stability Measures</title>
              <link>https://www.bbc.com/news/business-99112233</link>
              <pubDate>Thu, 17 Dec 2026 06:45:00 GMT</pubDate>
              <description>Central bank governors from major economies outlined updated inflation and interest rate projections following quarterly policy meetings in Frankfurt. Financial markets across Europe and Asia responded with steady sovereign bond yields and calmer currency trading. Economists noted that the coordinated guidance reduces cross-border refinancing uncertainty heading into next quarter.</description>
            </item>
          </channel>
        </rss>"""

        rss_client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    text=rss_payload,
                    headers={"content-type": "application/rss+xml"},
                )
            )
        )
        keyless_service = NewsService(
            api_key="YOUR_NEW_API_KEY_HERE",  # Placeholder normalized to None -> automatic RSS fallback
            storage=self.storage,
            http_client=rss_client,
            enable_rss_fallback=True,
        )
        try:
            self.assertIsNone(keyless_service.api_key)
            conflict_feed = await keyless_service.get_category_feed(
                "conflicts", now_utc=self.now_utc
            )
            self.assertIsNone(conflict_feed.error_kind)
            self.assertGreaterEqual(len(conflict_feed.articles), 1)
            first = conflict_feed.articles[0]
            self.assertIn("Unconfirmed Border Ceasefire Claims", first.title)
            self.assertIn("pending independent verification", first.summary)
        finally:
            await rss_client.aclose()


if __name__ == "__main__":
    unittest.main()
