"""Unit tests for configuration parsing and validation."""

import os
import tempfile
import unittest
from pathlib import Path

from bot.config import extract_sheet_id_and_gid, load_config, parse_checkin_time


class ConfigTests(unittest.TestCase):
    def test_extract_sheet_id_and_gid(self) -> None:
        url = "https://docs.google.com/spreadsheets/d/1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A/edit?usp=sharing#gid=12345"
        sheet_id, gid = extract_sheet_id_and_gid(url)
        self.assertEqual(sheet_id, "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
        self.assertEqual(gid, "12345")

        raw_id, raw_gid = extract_sheet_id_and_gid("1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
        self.assertEqual(raw_id, "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
        self.assertIsNone(raw_gid)

    def test_parse_checkin_time(self) -> None:
        self.assertEqual(parse_checkin_time("23:30"), (23, 30))
        with self.assertRaises(ValueError):
            parse_checkin_time("25:00")
        with self.assertRaises(ValueError):
            parse_checkin_time("invalid")

    def test_load_config_from_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "TELEGRAM_BOT_TOKEN=999:abc\n"
                "GOOGLE_SHEET_URL=https://docs.google.com/spreadsheets/d/1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A/edit\n"
                "TIMEZONE=Asia/Tashkent\n"
                "CHECKIN_TIME=23:30\n"
                "ALLOWED_CHAT_IDS=111, 222\n"
                "NEWS_API_KEY=wn_test_key_123\n"
                "NEWS_LANGUAGE=en\n"
                "NEWS_ARTICLES_PER_PAGE=5\n"
                "NEWS_CACHE_MINUTES=20\n",
                encoding="utf-8",
            )
            old_keys = {
                k: os.environ.pop(k, None)
                for k in (
                    "TELEGRAM_BOT_TOKEN",
                    "GOOGLE_SHEET_URL",
                    "TIMEZONE",
                    "CHECKIN_TIME",
                    "ALLOWED_CHAT_IDS",
                    "PORT",
                    "HOST",
                    "NEWS_API_KEY",
                    "WORLD_NEWS_API_KEY",
                    "NEWS_PROVIDER",
                    "NEWS_LANGUAGE",
                    "NEWS_ARTICLES_PER_PAGE",
                    "NEWS_CACHE_MINUTES",
                )
            }
            try:
                cfg = load_config(env_file)
                self.assertEqual(cfg.bot_token, "999:abc")
                self.assertEqual(cfg.sheet_id, "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
                self.assertEqual(cfg.checkin_hour, 23)
                self.assertEqual(cfg.checkin_minute, 30)
                self.assertEqual(cfg.allowed_chat_ids, frozenset({111, 222}))
                self.assertIsNone(cfg.health_port)
                self.assertEqual(cfg.health_host, "0.0.0.0")
                self.assertEqual(cfg.news_api_key, "wn_test_key_123")
                self.assertEqual(cfg.news_provider, "worldnews")
                self.assertEqual(cfg.news_language, "en")
                self.assertEqual(cfg.news_articles_per_page, 5)
                self.assertEqual(cfg.news_cache_minutes, 20)

                os.environ["PORT"] = "10000"
                cfg_with_port = load_config(env_file)
                self.assertEqual(cfg_with_port.health_port, 10000)

                os.environ["PORT"] = "70000"
                with self.assertRaises(ValueError):
                    load_config(env_file)
            finally:
                for k, v in old_keys.items():
                    if v is not None:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
