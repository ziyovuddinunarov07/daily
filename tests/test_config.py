"""Unit tests for configuration parsing and validation."""

import os
import tempfile
import unittest
from pathlib import Path

from bot.config import (
    clean_apps_script_url,
    extract_document_source,
    extract_sheet_id_and_gid,
    is_apps_script_url,
    load_config,
    parse_checkin_time,
    parse_time_hhmm,
    persist_env_var,
)


class ConfigTests(unittest.TestCase):
    def test_extract_sheet_and_doc_sources(self) -> None:
        url = "https://docs.google.com/spreadsheets/d/1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A/edit?usp=sharing#gid=12345"
        sheet_id, gid = extract_sheet_id_and_gid(url)
        self.assertEqual(sheet_id, "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
        self.assertEqual(gid, "12345")

        doc_url = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz123456/edit"
        doc_id, doc_gid, doc_kind = extract_document_source(doc_url)
        self.assertEqual(doc_id, "1AbCdEfGhIjKlMnOpQrStUvWxYz123456")
        self.assertIsNone(doc_gid)
        self.assertEqual(doc_kind, "document")

        raw_id, raw_gid = extract_sheet_id_and_gid("1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
        self.assertEqual(raw_id, "1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A")
        self.assertIsNone(raw_gid)

    def test_parse_checkin_and_reminder_times(self) -> None:
        self.assertEqual(parse_checkin_time("23:30"), (23, 30))
        self.assertEqual(parse_time_hhmm("07:00", setting_name="TASK_REMINDER_START"), (7, 0))
        self.assertEqual(parse_time_hhmm("23:00", setting_name="TASK_REMINDER_END"), (23, 0))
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
                "TASK_REMINDER_START=07:00\n"
                "TASK_REMINDER_END=23:00\n"
                "TASK_REMINDER_INTERVAL=60\n"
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
                    "GOOGLE_DOCS_URL",
                    "TIMEZONE",
                    "TASK_REMINDER_START",
                    "TASK_REMINDER_END",
                    "TASK_REMINDER_INTERVAL",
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
                self.assertEqual((cfg.reminder_start_hour, cfg.reminder_start_minute), (7, 0))
                self.assertEqual((cfg.reminder_end_hour, cfg.reminder_end_minute), (23, 0))
                self.assertEqual(cfg.reminder_interval_minutes, 60)

                # Placeholder NEWS_API_KEY is normalized to None so keyless fallback activates cleanly
                os.environ["NEWS_API_KEY"] = "YOUR_NEW_API_KEY_HERE"
                cfg_placeholder = load_config(env_file)
                self.assertIsNone(cfg_placeholder.news_api_key)
                os.environ.pop("NEWS_API_KEY", None)

                os.environ["PORT"] = "10000"
                cfg_with_port = load_config(env_file)
                self.assertEqual(cfg_with_port.health_port, 10000)

                os.environ["PORT"] = "70000"
                with self.assertRaises(ValueError):
                    load_config(env_file)
                os.environ.pop("PORT", None)

                # GOOGLE_SHEET_GID and GOOGLE_SERVICE_ACCOUNT_JSON (raw & base64) load cleanly
                import base64
                import json

                sa_payload = json.dumps(
                    {
                        "type": "service_account",
                        "client_email": "bot@test.iam.gserviceaccount.com",
                        "private_key": "-----BEGIN PRIVATE KEY-----\\nMIIB...\\n-----END PRIVATE KEY-----\\n",
                    }
                )
                os.environ["GOOGLE_SHEET_GID"] = "1001"
                os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"] = sa_payload
                cfg_sa = load_config(env_file)
                self.assertEqual(cfg_sa.sheet_gid, "1001")
                self.assertIsNotNone(cfg_sa.service_account_info)
                assert cfg_sa.service_account_info is not None
                self.assertEqual(
                    cfg_sa.service_account_info["client_email"],
                    "bot@test.iam.gserviceaccount.com",
                )
                self.assertIn("\n", cfg_sa.service_account_info["private_key"])

                b64_sa = base64.b64encode(sa_payload.encode("utf-8")).decode("ascii")
                os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"] = b64_sa
                cfg_b64 = load_config(env_file)
                assert cfg_b64.service_account_info is not None
                self.assertEqual(
                    cfg_b64.service_account_info["client_email"],
                    "bot@test.iam.gserviceaccount.com",
                )
                os.environ.pop("GOOGLE_SHEET_GID", None)
                os.environ.pop("GOOGLE_SERVICE_ACCOUNT_JSON", None)

                # GOOGLE_APPS_SCRIPT_URL (including accidental quotes and Workspace URLs) loads persistently
                quoted_script_url = '"https://script.google.com/macros/s/AKfycbxPersistRenderTest123/exec"'
                os.environ["GOOGLE_APPS_SCRIPT_URL"] = quoted_script_url
                cfg_script = load_config(env_file)
                self.assertEqual(
                    cfg_script.apps_script_url,
                    "https://script.google.com/macros/s/AKfycbxPersistRenderTest123/exec",
                )
                self.assertTrue(cfg_script.has_two_way_config)
                os.environ.pop("GOOGLE_APPS_SCRIPT_URL", None)
            finally:
                for k, v in old_keys.items():
                    if v is not None:
                        os.environ[k] = v

    def test_apps_script_url_validation_and_env_file_persistence(self) -> None:
        self.assertTrue(
            is_apps_script_url("https://script.google.com/macros/s/AKfycbx123_abc-DEF/exec")
        )
        self.assertTrue(
            is_apps_script_url('"https://script.google.com/macros/s/AKfycbx123_abc-DEF/exec"')
        )
        self.assertTrue(
            is_apps_script_url(
                "https://script.google.com/a/macros/example.edu/s/AKfycbx123_abc-DEF/exec"
            )
        )
        self.assertFalse(
            is_apps_script_url(
                "https://docs.google.com/spreadsheets/d/1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A/edit"
            )
        )
        self.assertEqual(
            clean_apps_script_url(" 'https://script.google.com/macros/s/abc/exec' "),
            "https://script.google.com/macros/s/abc/exec",
        )

        with tempfile.TemporaryDirectory() as tmp:
            created_env = Path(tmp) / ".env"
            self.assertFalse(persist_env_var("GOOGLE_APPS_SCRIPT_URL", "https://example", created_env))
            self.assertTrue(
                persist_env_var(
                    "GOOGLE_APPS_SCRIPT_URL",
                    "https://script.google.com/macros/s/first/exec",
                    created_env,
                    create_if_missing=True,
                )
            )
            self.assertIn(
                "GOOGLE_APPS_SCRIPT_URL=https://script.google.com/macros/s/first/exec",
                created_env.read_text(encoding="utf-8"),
            )
            self.assertTrue(
                persist_env_var(
                    "GOOGLE_APPS_SCRIPT_URL",
                    "https://script.google.com/macros/s/second/exec",
                    created_env,
                )
            )
            text = created_env.read_text(encoding="utf-8")
            self.assertIn(
                "GOOGLE_APPS_SCRIPT_URL=https://script.google.com/macros/s/second/exec",
                text,
            )
            self.assertNotIn("first", text)


if __name__ == "__main__":
    unittest.main()
