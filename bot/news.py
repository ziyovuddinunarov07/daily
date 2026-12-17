"""International World News client, deduplication, 3-5 sentence summarizer, and cache."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import html
import json
import logging
import re
import time
from typing import Any
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

import httpx

from bot.models import NewsArticle, NewsFeedResult
from bot.storage import Storage

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NewsCategorySpec:
    """Metadata and query configuration for a Telegram News category."""

    key: str
    button_label: str
    short_label: str
    header_title: str
    worldnews_categories: str
    keywords_by_lang: dict[str, str]
    relevance_terms: tuple[str, ...]
    lookback_hours: int = 72
    gnews_category: str = "world"
    newsdata_category: str = "world"


NEWS_CATEGORIES: dict[str, NewsCategorySpec] = {
    "breaking": NewsCategorySpec(
        key="breaking",
        button_label="🔥 Breaking News",
        short_label="Breaking News",
        header_title="🔥 BREAKING INTERNATIONAL NEWS",
        worldnews_categories="politics,business",
        keywords_by_lang={
            "en": "urgent OR crisis OR ceasefire OR summit OR central bank OR emergency OR sanctions OR election",
            "ru": "срочно OR кризис OR саммит OR перемирие OR санкции OR выборы",
            "uz": "shoshilinch OR inqiroz OR sammit OR saylov OR sanksiya",
        },
        relevance_terms=(),
        lookback_hours=18,
        gnews_category="world",
        newsdata_category="top",
    ),
    "latest": NewsCategorySpec(
        key="latest",
        button_label="📰 Latest News",
        short_label="Latest International",
        header_title="📰 LATEST INTERNATIONAL NEWS",
        worldnews_categories="politics,business,technology,science,sports",
        keywords_by_lang={
            "en": "global OR international OR government OR market OR technology OR military OR economy",
            "ru": "мир OR международный OR экономика OR правительство OR технологии",
            "uz": "jahon OR xalqaro OR iqtisodiyot OR hukumat OR texnologiya",
        },
        relevance_terms=(),
        lookback_hours=24,
        gnews_category="general",
        newsdata_category="world",
    ),
    "world": NewsCategorySpec(
        key="world",
        button_label="🌍 Top World News",
        short_label="World",
        header_title="🌍 TOP WORLD NEWS",
        worldnews_categories="politics",
        keywords_by_lang={
            "en": "international OR diplomatic OR summit OR United Nations OR treaty OR global OR foreign",
            "ru": "международный OR дипломатия OR ООН OR саммит OR договор OR мировой",
            "uz": "xalqaro OR diplomatiya OR BMT OR sammit OR jahon",
        },
        relevance_terms=(
            "world",
            "international",
            "global",
            "un",
            "united nations",
            "summit",
            "minister",
            "president",
            "diplomat",
            "treaty",
            "europe",
            "asia",
            "middle east",
            "africa",
            "foreign",
            "country",
            "countries",
        ),
        lookback_hours=48,
        gnews_category="world",
        newsdata_category="world",
    ),
    "economy": NewsCategorySpec(
        key="economy",
        button_label="💰 Economy & Finance",
        short_label="Economy & Finance",
        header_title="💰 ECONOMY & FINANCE",
        worldnews_categories="business",
        keywords_by_lang={
            "en": "economy OR inflation OR central bank OR interest rates OR GDP OR IMF OR fiscal OR currency",
            "ru": "экономика OR инфляция OR центробанк OR ставка OR ВВП OR МВФ OR валюта",
            "uz": "iqtisodiyot OR inflyatsiya OR markaziy bank OR YaIM OR valyuta",
        },
        relevance_terms=(
            "econom",
            "inflation",
            "bank",
            "rate",
            "gdp",
            "imf",
            "world bank",
            "fiscal",
            "monetary",
            "currency",
            "dollar",
            "euro",
            "debt",
            "bond",
            "treasury",
            "tax",
            "finance",
            "financial",
            "recession",
            "growth",
        ),
        lookback_hours=72,
        gnews_category="business",
        newsdata_category="business",
    ),
    "business": NewsCategorySpec(
        key="business",
        button_label="💼 Business & Markets",
        short_label="Business & Markets",
        header_title="💼 BUSINESS & MARKETS",
        worldnews_categories="business",
        keywords_by_lang={
            "en": "markets OR stocks OR earnings OR trade OR company OR acquisition OR shares OR export",
            "ru": "рынок OR акции OR компания OR торговля OR прибыль OR инвестиции",
            "uz": "bozor OR kompaniya OR savdo OR investitsiya OR eksport",
        },
        relevance_terms=(
            "market",
            "stock",
            "share",
            "earning",
            "revenue",
            "profit",
            "company",
            "corp",
            "firm",
            "trade",
            "tariff",
            "export",
            "import",
            "merger",
            "acquisition",
            "deal",
            "investor",
            "investment",
            "ceo",
            "industry",
            "oil",
            "supply chain",
        ),
        lookback_hours=72,
        gnews_category="business",
        newsdata_category="business",
    ),
    "conflicts": NewsCategorySpec(
        key="conflicts",
        button_label="⚔️ Wars & Conflicts",
        short_label="Wars & Conflicts",
        header_title="⚔️ WARS & GEOPOLITICAL CONFLICTS",
        worldnews_categories="politics",
        keywords_by_lang={
            "en": "war OR conflict OR military OR ceasefire OR defense OR troops OR airstrike OR security",
            "ru": "война OR конфликт OR военный OR перемирие OR оборона OR безопасность",
            "uz": "urush OR mojaro OR harbiy OR mudofaa OR xavfsizlik",
        },
        relevance_terms=(
            "war",
            "conflict",
            "military",
            "ceasefire",
            "troop",
            "defense",
            "defence",
            "airstrike",
            "missile",
            "drone",
            "army",
            "navy",
            "nato",
            "border",
            "peace",
            "peacekeeper",
            "armed",
            "artillery",
            "forces",
            "sanction",
            "hostage",
            "frontline",
            "invasion",
        ),
        lookback_hours=72,
        gnews_category="world",
        newsdata_category="politics",
    ),
    "politics": NewsCategorySpec(
        key="politics",
        button_label="🏛 Politics & Government",
        short_label="Politics & Government",
        header_title="🏛 POLITICS & GOVERNMENT",
        worldnews_categories="politics",
        keywords_by_lang={
            "en": "election OR parliament OR president OR government OR prime minister OR legislation OR coalition",
            "ru": "выборы OR парламент OR президент OR правительство OR закон OR министр",
            "uz": "saylov OR parlament OR prezident OR hukumat OR qonun",
        },
        relevance_terms=(
            "election",
            "vote",
            "voter",
            "parliament",
            "congress",
            "senate",
            "president",
            "prime minister",
            "government",
            "cabinet",
            "minister",
            "policy",
            "law",
            "bill",
            "legislation",
            "coalition",
            "opposition",
            "court",
            "referendum",
        ),
        lookback_hours=72,
        gnews_category="nation",
        newsdata_category="politics",
    ),
    "sports": NewsCategorySpec(
        key="sports",
        button_label="⚽ Sports",
        short_label="Sports",
        header_title="⚽ INTERNATIONAL SPORTS",
        worldnews_categories="sports",
        keywords_by_lang={
            "en": "football OR soccer OR Champions League OR Premier League OR FIFA OR tournament OR championship",
            "ru": "футбол OR Лига чемпионов OR ФИФА OR чемпионат OR матч OR турнир",
            "uz": "futbol OR chempionat OR FIFA OR turnir OR sport",
        },
        relevance_terms=(
            "football",
            "soccer",
            "league",
            "fifa",
            "uefa",
            "cup",
            "match",
            "coach",
            "goal",
            "club",
            "player",
            "team",
            "tournament",
            "champion",
            "olympic",
            "tennis",
            "formula 1",
            "f1",
            "basketball",
            "nba",
            "stadium",
            "final",
        ),
        lookback_hours=72,
        gnews_category="sports",
        newsdata_category="sports",
    ),
    "tech": NewsCategorySpec(
        key="tech",
        button_label="🤖 Technology & Artificial Intelligence",
        short_label="Technology & AI",
        header_title="🤖 TECHNOLOGY & ARTIFICIAL INTELLIGENCE",
        worldnews_categories="technology",
        keywords_by_lang={
            "en": "artificial intelligence OR AI OR semiconductor OR software OR OpenAI OR Google OR Microsoft OR Apple",
            "ru": "искусственный интеллект OR ИИ OR чипы OR технологии OR софт OR нейросеть",
            "uz": "sun'iy intellekt OR texnologiya OR dastur OR chip",
        },
        relevance_terms=(
            "ai",
            "artificial intelligence",
            "model",
            "chip",
            "semiconductor",
            "software",
            "cyber",
            "cloud",
            "tech",
            "openai",
            "google",
            "microsoft",
            "apple",
            "nvidia",
            "meta",
            "amazon",
            "robot",
            "startup",
            "data",
            "computing",
            "digital",
        ),
        lookback_hours=72,
        gnews_category="technology",
        newsdata_category="technology",
    ),
    "science": NewsCategorySpec(
        key="science",
        button_label="🔬 Science & Innovation",
        short_label="Science & Innovation",
        header_title="🔬 SCIENCE & INNOVATION",
        worldnews_categories="science",
        keywords_by_lang={
            "en": "research OR discovery OR scientists OR space OR NASA OR physics OR medicine OR climate",
            "ru": "наука OR исследование OR открытие OR космос OR физика OR медицина",
            "uz": "ilm-fan OR tadqiqot OR kashfiyot OR koinot OR tibbiyot",
        },
        relevance_terms=(
            "scien",
            "research",
            "study",
            "discover",
            "space",
            "nasa",
            "esa",
            "telescope",
            "orbit",
            "planet",
            "physic",
            "quantum",
            "biolog",
            "medical",
            "gene",
            "vaccine",
            "climate",
            "energy",
            "fusion",
            "laboratory",
            "innovation",
        ),
        lookback_hours=96,
        gnews_category="science",
        newsdata_category="science",
    ),
}

# Reputable international publishers: domain suffix -> (Canonical Name, Tier 1..2 where 2 is flagship)
_REPUTABLE_PUBLISHERS: dict[str, tuple[str, int]] = {
    "reuters.com": ("Reuters", 2),
    "apnews.com": ("Associated Press", 2),
    "bbc.com": ("BBC News", 2),
    "bbc.co.uk": ("BBC News", 2),
    "ft.com": ("Financial Times", 2),
    "bloomberg.com": ("Bloomberg", 2),
    "economist.com": ("The Economist", 2),
    "wsj.com": ("The Wall Street Journal", 2),
    "aljazeera.com": ("Al Jazeera", 2),
    "dw.com": ("Deutsche Welle", 2),
    "france24.com": ("France 24", 2),
    "theguardian.com": ("The Guardian", 2),
    "nytimes.com": ("The New York Times", 2),
    "washingtonpost.com": ("The Washington Post", 2),
    "cnbc.com": ("CNBC", 2),
    "euronews.com": ("Euronews", 2),
    "nikkei.com": ("Nikkei Asia", 2),
    "scmp.com": ("South China Morning Post", 2),
    "politico.com": ("Politico", 2),
    "politico.eu": ("Politico Europe", 2),
    "foreignpolicy.com": ("Foreign Policy", 2),
    "foreignaffairs.com": ("Foreign Affairs", 2),
    "npr.org": ("NPR", 2),
    "pbs.org": ("PBS News", 2),
    "abc.net.au": ("ABC News Australia", 2),
    "cbc.ca": ("CBC News", 2),
    "japantimes.co.jp": ("The Japan Times", 2),
    "straitstimes.com": ("The Straits Times", 2),
    "channelnewsasia.com": ("CNA", 2),
    "swissinfo.ch": ("SWI swissinfo", 2),
    "independent.co.uk": ("The Independent", 1),
    "telegraph.co.uk": ("The Telegraph", 1),
    "sky.com": ("Sky News", 1),
    "skysports.com": ("Sky Sports", 2),
    "espn.com": ("ESPN", 2),
    "theathletic.com": ("The Athletic", 2),
    "goal.com": ("GOAL", 1),
    "uefa.com": ("UEFA", 2),
    "fifa.com": ("FIFA", 2),
    "autosport.com": ("Autosport", 1),
    "motorsport.com": ("Motorsport", 1),
    "techcrunch.com": ("TechCrunch", 2),
    "arstechnica.com": ("Ars Technica", 2),
    "theverge.com": ("The Verge", 2),
    "wired.com": ("Wired", 2),
    "technologyreview.com": ("MIT Technology Review", 2),
    "venturebeat.com": ("VentureBeat", 1),
    "zdnet.com": ("ZDNET", 1),
    "cnet.com": ("CNET", 1),
    "ieee.org": ("IEEE Spectrum", 2),
    "nature.com": ("Nature", 2),
    "science.org": ("Science", 2),
    "newscientist.com": ("New Scientist", 2),
    "scientificamerican.com": ("Scientific American", 2),
    "space.com": ("Space.com", 2),
    "sciencedaily.com": ("ScienceDaily", 2),
    "phys.org": ("Phys.org", 2),
    "statnews.com": ("STAT News", 2),
    "marketwatch.com": ("MarketWatch", 1),
    "barrons.com": ("Barron's", 2),
    "forbes.com": ("Forbes", 1),
    "fortune.com": ("Fortune", 1),
    "businessinsider.com": ("Business Insider", 1),
    "axios.com": ("Axios", 2),
    "time.com": ("TIME", 2),
    "newsweek.com": ("Newsweek", 1),
    "latimes.com": ("Los Angeles Times", 1),
    "usatoday.com": ("USA Today", 1),
    "cnn.com": ("CNN", 1),
    "cbsnews.com": ("CBS News", 1),
    "nbcnews.com": ("NBC News", 1),
    "abcnews.go.com": ("ABC News", 1),
    "irishTimes.com".lower(): ("The Irish Times", 1),
    "thehindu.com": ("The Hindu", 1),
    "kyodonews.net": ("Kyodo News", 2),
    "yonhapnews.co.kr": ("Yonhap News", 2),
    "en.yna.co.kr": ("Yonhap News", 2),
}

_LOW_QUALITY_DOMAINS: frozenset[str] = frozenset(
    {
        "dailymail.co.uk",
        "thesun.co.uk",
        "nypost.com",
        "tmz.com",
        "buzzfeed.com",
        "breitbart.com",
        "infowars.com",
        "rt.com",
        "sputniknews.com",
        "prnewswire.com",
        "businesswire.com",
        "globenewswire.com",
    }
)

_CLICKBAIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\byou won'?t believe\b", re.IGNORECASE),
    re.compile(r"\bshocking (?:trick|secret|reason|truth)\b", re.IGNORECASE),
    re.compile(r"\bdoctors hate\b", re.IGNORECASE),
    re.compile(r"\b(?:promo code|coupon code|casino|betting odds|parlay|horoscope|lottery numbers)\b", re.IGNORECASE),
    re.compile(r"\b(?:sponsored content|partner content|paid advertisement)\b", re.IGNORECASE),
    re.compile(r"\bwhat happens next will\b", re.IGNORECASE),
)

_BOILERPLATE_SENTENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:sign up|subscribe)\s+(?:for|to)\b", re.IGNORECASE),
    re.compile(r"\b(?:read more|click here|tap here|follow us on|watch live|listen to our podcast)\b", re.IGNORECASE),
    re.compile(r"\b(?:all rights reserved|copyright\s*©|terms of use|privacy policy)\b", re.IGNORECASE),
    re.compile(r"\b(?:reporting by|editing by|writing by|additional reporting by)\b", re.IGNORECASE),
    re.compile(r"\b(?:our standards:\s*the thomson reuters trust principles)\b", re.IGNORECASE),
    re.compile(r"^(?:photo|image|video|file photo|caption|credit)\s*:", re.IGNORECASE),
)

_NON_BREAKING_TRIVIAL_RE = re.compile(
    r"\b(?:celebrity|red carpet|kardashian|horoscope|recipe|fashion week|box office|reality tv|dating|wedding dress)\b",
    re.IGNORECASE,
)

_PURE_SPORTS_HEADLINE_RE = re.compile(
    r"\b(?:intercontinental cup|champions league|premier league|europa league|hat-trick|quarter-final|semi-final|goalscorer|free-kick|penalty shootout)\b",
    re.IGNORECASE,
)

_ALLEGATION_OR_DEVELOPING_RE = re.compile(
    r"\b(?:alleged|alleges|alleging|allegation|claimed|claims|claiming|accused|accuses|unconfirmed|unverified|disputed|denied|denies|reportedly|initial reports|developing story)\b",
    re.IGNORECASE,
)

_PLACEHOLDER_API_KEYS: frozenset[str] = frozenset(
    {
        "your_new_api_key_here",
        "your_api_key",
        "your_api_key_here",
        "your_world_news_api_key_here",
        "paste_your_key_here",
        "changeme",
        "replace_me",
    }
)

# Curated Tier-1 international RSS/Atom feeds (used when NEWS_PROVIDER=rss or no API key is set)
_RSS_FEEDS_BY_CATEGORY: dict[str, tuple[tuple[str, str], ...]] = {
    "breaking": (
        ("https://feeds.bbci.co.uk/news/world/rss.xml", "BBC News"),
        ("https://www.theguardian.com/world/rss", "The Guardian"),
        ("https://www.aljazeera.com/xml/rss/all.xml", "Al Jazeera"),
        ("https://rss.nytimes.com/services/xml/rss/nyt/World.xml", "The New York Times"),
        ("https://rss.dw.com/xml/rss-en-world", "Deutsche Welle"),
    ),
    "latest": (
        ("https://feeds.bbci.co.uk/news/world/rss.xml", "BBC News"),
        ("https://www.theguardian.com/world/rss", "The Guardian"),
        ("https://www.aljazeera.com/xml/rss/all.xml", "Al Jazeera"),
        ("https://www.france24.com/en/rss", "France 24"),
        (
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362",
            "CNBC",
        ),
    ),
    "world": (
        ("https://feeds.bbci.co.uk/news/world/rss.xml", "BBC News"),
        ("https://www.theguardian.com/world/rss", "The Guardian"),
        ("https://rss.nytimes.com/services/xml/rss/nyt/World.xml", "The New York Times"),
        ("https://www.aljazeera.com/xml/rss/all.xml", "Al Jazeera"),
        ("https://feeds.npr.org/1004/rss.xml", "NPR"),
    ),
    "economy": (
        ("https://www.theguardian.com/business/economics/rss", "The Guardian"),
        (
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
            "CNBC",
        ),
        (
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
            "CNBC",
        ),
        ("https://rss.nytimes.com/services/xml/rss/nyt/Economy.xml", "The New York Times"),
        ("https://feeds.bbci.co.uk/news/business/rss.xml", "BBC News"),
    ),
    "business": (
        ("https://www.theguardian.com/uk/business/rss", "The Guardian"),
        (
            "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10001147",
            "CNBC",
        ),
        ("https://rss.nytimes.com/services/xml/rss/nyt/Business.xml", "The New York Times"),
        ("https://feeds.bbci.co.uk/news/business/rss.xml", "BBC News"),
        ("https://rss.dw.com/xml/rss-en-bus", "Deutsche Welle"),
    ),
    "conflicts": (
        ("https://www.theguardian.com/world/rss", "The Guardian"),
        ("https://www.aljazeera.com/xml/rss/all.xml", "Al Jazeera"),
        ("https://feeds.bbci.co.uk/news/world/rss.xml", "BBC News"),
        ("https://www.france24.com/en/rss", "France 24"),
        (
            "https://news.un.org/feed/subscribe/en/news/topic/peace-and-security/rss.xml",
            "United Nations",
        ),
    ),
    "politics": (
        ("https://www.theguardian.com/world/rss", "The Guardian"),
        ("https://www.theguardian.com/politics/rss", "The Guardian"),
        ("https://feeds.bbci.co.uk/news/politics/rss.xml", "BBC News"),
        ("https://rss.nytimes.com/services/xml/rss/nyt/Politics.xml", "The New York Times"),
        ("https://rss.politico.com/politics-news.xml", "Politico"),
    ),
    "sports": (
        ("https://feeds.bbci.co.uk/sport/football/rss.xml", "BBC News"),
        ("https://feeds.bbci.co.uk/sport/rss.xml", "BBC News"),
        ("https://www.theguardian.com/football/rss", "The Guardian"),
        ("https://www.theguardian.com/uk/sport/rss", "The Guardian"),
        ("https://www.espn.com/espn/rss/news", "ESPN"),
    ),
    "tech": (
        ("https://www.theguardian.com/uk/technology/rss", "The Guardian"),
        ("https://feeds.arstechnica.com/arstechnica/index", "Ars Technica"),
        ("https://techcrunch.com/feed/", "TechCrunch"),
        ("https://www.theverge.com/rss/index.xml", "The Verge"),
        ("https://www.technologyreview.com/feed/", "MIT Technology Review"),
        ("https://feeds.bbci.co.uk/news/technology/rss.xml", "BBC News"),
    ),
    "science": (
        ("https://www.theguardian.com/science/rss", "The Guardian"),
        ("https://www.sciencedaily.com/rss/top/science.xml", "ScienceDaily"),
        ("https://www.space.com/feeds/all", "Space.com"),
        ("https://feeds.bbci.co.uk/news/science_and_environment/rss.xml", "BBC News"),
        ("https://rss.nytimes.com/services/xml/rss/nyt/Science.xml", "The New York Times"),
    ),
}

_RSS_FEEDS_BY_LANGUAGE: dict[str, tuple[tuple[str, str], ...]] = {
    "ru": (
        ("https://feeds.bbci.co.uk/russian/rss.xml", "BBC News"),
        ("https://rss.dw.com/xml/rss-ru-all", "Deutsche Welle"),
    ),
    "uz": (
        ("https://feeds.bbci.co.uk/uzbek/lat/rss.xml", "BBC News"),
    ),
}

_BLOCK_HTML_TAG_RE = re.compile(r"</?(?:p|div|li|ul|ol|br|h[1-6]|tr|blockquote)\b[^>]*>", re.IGNORECASE)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_TRAILING_CHARS_RE = re.compile(r"\s*\[\+\d+\s*chars?\]\s*$", re.IGNORECASE)
_WIRE_DATELINE_RE = re.compile(
    r"^(?:[A-Z][A-Z\s,./-]{1,35}\s*\((?:Reuters|AP|AFP|Bloomberg)\)\s*[-—–:]\s*)",
)
_ABBREV_PROTECT_RE = re.compile(
    r"\b(U\.S|U\.K|E\.U|U\.N|Mr|Mrs|Ms|Dr|Prof|St|Gen|Col|Sen|Rep|Gov|Inc|Corp|Ltd|Co|vs|No|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\."
)
_DECIMAL_PROTECT_RE = re.compile(r"(\d)\.(\d)")
_TOKEN_RE = re.compile(r"[a-zA-Z0-9]{3,}")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "with",
        "from",
        "this",
        "have",
        "has",
        "had",
        "are",
        "was",
        "were",
        "will",
        "would",
        "could",
        "should",
        "into",
        "over",
        "after",
        "before",
        "amid",
        "says",
        "said",
        "new",
        "more",
        "than",
        "its",
        "their",
        "they",
        "them",
        "about",
        "also",
        "been",
        "being",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "whose",
        "why",
        "how",
        "not",
        "but",
        "out",
        "all",
        "any",
        "can",
        "may",
        "might",
        "one",
        "two",
        "three",
        "first",
        "year",
        "years",
        "today",
        "week",
        "month",
        "day",
        "news",
        "report",
        "reports",
    }
)


def _scrub_secret(text: str, secret: str | None) -> str:
    if not text:
        return ""
    cleaned = text
    if secret and len(secret) >= 4:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"(api[-_]?key=)[^&\s]+", r"\1[REDACTED]", cleaned, flags=re.IGNORECASE)
    return cleaned


def extract_publisher_info(url: str, explicit_source: str = "") -> tuple[str, int, bool]:
    """Return (plain_publisher_name, reputation_tier_0_to_2, is_blocked) from article URL/source."""
    domain = ""
    if url:
        try:
            netloc = urlparse(url).netloc.lower().strip()
            if netloc.startswith("www."):
                netloc = netloc[4:]
            if netloc.startswith("m."):
                netloc = netloc[2:]
            if netloc.startswith("edition."):
                netloc = netloc[8:]
            if netloc.startswith("uk.") or netloc.startswith("us."):
                netloc = netloc[3:]
            domain = netloc
        except ValueError:
            domain = ""

    if domain:
        for blocked in _LOW_QUALITY_DOMAINS:
            if domain == blocked or domain.endswith("." + blocked):
                return ("", 0, True)

        for known_domain, (pub_name, tier) in _REPUTABLE_PUBLISHERS.items():
            if domain == known_domain or domain.endswith("." + known_domain):
                return (pub_name, tier, False)

    if explicit_source.strip():
        cleaned_src = _URL_RE.sub("", html.unescape(explicit_source)).strip()
        cleaned_src = re.sub(r"\s+", " ", cleaned_src)
        for pub_name, tier in _REPUTABLE_PUBLISHERS.values():
            if cleaned_src.lower() == pub_name.lower():
                return (pub_name, tier, False)
        return (cleaned_src[:48], 1, False)

    if domain:
        parts = domain.split(".")
        core = parts[-2] if len(parts) >= 2 else parts[0]
        if len(core) <= 3 and core.isalpha():
            return (core.upper(), 0, False)
        humanized = core.replace("-", " ").replace("_", " ").title()
        return (humanized, 0, False)

    return ("International Wire", 0, False)


def is_clickbait_or_junk(title: str) -> bool:
    """Return True if a headline looks like clickbait, spam, or screaming tabloid copy."""
    cleaned = title.strip()
    if len(cleaned) < 15:
        return True
    for pat in _CLICKBAIT_PATTERNS:
        if pat.search(cleaned):
            return True
    letters = [ch for ch in cleaned if ch.isalpha()]
    if len(letters) >= 20:
        upper_ratio = sum(1 for ch in letters if ch.isupper()) / len(letters)
        if upper_ratio > 0.75:
            return True
    if cleaned.count("!") >= 2 or cleaned.count("?") >= 2:
        return True
    return False


def normalize_news_api_key(raw: str | None) -> str | None:
    """Strip whitespace and reject placeholder sample API keys."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in _PLACEHOLDER_API_KEYS:
        return None
    return cleaned


def _clean_raw_prose(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = _BLOCK_HTML_TAG_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _TRAILING_CHARS_RE.sub("", text)
    text = _URL_RE.sub("", text)
    text = text.replace("\r", "\n")
    paragraphs = [re.sub(r"[ \t]+", " ", p).strip() for p in text.split("\n")]
    normalized_paragraphs: list[str] = []
    for p in paragraphs:
        if not p:
            continue
        if p[-1] not in ".!?:;" and len(p) > 25:
            p = p + "."
        normalized_paragraphs.append(p)
    joined = " ".join(normalized_paragraphs)
    joined = _WIRE_DATELINE_RE.sub("", joined).strip()
    return re.sub(r"\s+", " ", joined).strip()


def _split_sentences(text: str) -> list[str]:
    if not text:
        return []
    protected = _ABBREV_PROTECT_RE.sub(r"\1<DOT>", text)
    protected = _DECIMAL_PROTECT_RE.sub(r"\1<DEC>\2", protected)
    raw_parts = re.split(r"(?<=[.!?])\s+(?=[\"'“‘(\[]?[A-ZА-ЯЁЎҚҒҲ0-9])", protected)
    sentences: list[str] = []
    for part in raw_parts:
        restored = part.replace("<DOT>", ".").replace("<DEC>", ".").strip()
        if not restored:
            continue
        if restored[-1] not in ".!?":
            # Avoid truncated half-sentences from upstream snippets
            if restored.endswith("...") or restored.endswith("…"):
                continue
            restored = restored + "."
        sentences.append(restored)
    return sentences


def _significant_tokens(text: str) -> frozenset[str]:
    tokens = {m.group(0).lower() for m in _TOKEN_RE.finditer(text.lower())}
    return frozenset(t for t in tokens if t not in _STOPWORDS)


def _token_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    union = len(a | b)
    smaller = min(len(a), len(b))
    jaccard = inter / union
    overlap = inter / smaller if smaller else 0.0
    return max(jaccard, overlap * 0.78)


def _is_same_story(tokens_a: frozenset[str], tokens_b: frozenset[str]) -> bool:
    """Return True when two headlines describe the same underlying news event."""
    if not tokens_a or not tokens_b:
        return False
    shared = len(tokens_a & tokens_b)
    if shared < 3:
        return False
    union = len(tokens_a | tokens_b)
    smaller = min(len(tokens_a), len(tokens_b))
    jaccard = shared / union
    overlap = shared / smaller if smaller else 0.0
    return jaccard >= 0.48 or (shared >= 4 and overlap >= 0.72)


def synthesize_neutral_summary(
    *,
    title: str,
    raw_summary: str,
    raw_text: str,
    corroborated_sources: tuple[str, ...] = (),
    include_corroboration_note: bool = False,
    max_sentences: int = 4,
    max_chars: int = 480,
) -> str:
    """Build a clear, factual 3-5 sentence summary without copying full articles or inventing facts."""
    clean_title = _clean_raw_prose(title)
    title_tokens = _significant_tokens(clean_title)

    candidates: list[str] = []
    for block in (_clean_raw_prose(raw_summary), _clean_raw_prose(raw_text)[:2600]):
        for sent in _split_sentences(block):
            if len(sent) < 32 or len(sent) > 300:
                continue
            if any(pat.search(sent) for pat in _BOILERPLATE_SENTENCE_PATTERNS):
                continue
            candidates.append(sent)

    selected: list[str] = []
    selected_token_sets: list[frozenset[str]] = []
    current_chars = 0

    for sent in candidates:
        sent_tokens = _significant_tokens(sent)
        if len(sent_tokens) < 4:
            continue
        # Skip a sentence if it merely repeats the exact headline without adding substance
        if (
            title_tokens
            and len(sent_tokens - title_tokens) <= 1
            and _token_similarity(sent_tokens, title_tokens) >= 0.85
        ):
            continue
        # Skip near-duplicate sentences already included
        if any(_token_similarity(sent_tokens, prev) >= 0.68 for prev in selected_token_sets):
            continue
        projected = current_chars + (1 if selected else 0) + len(sent)
        if projected > max_chars and len(selected) >= 3:
            break
        if projected > max_chars + 90 and selected:
            continue
        selected.append(sent)
        selected_token_sets.append(sent_tokens)
        current_chars = projected
        if len(selected) >= max_sentences:
            break

    # If strict length caps left fewer than 3 sentences and we have a fallback summary sentence, include it
    if not selected:
        fallback = _clean_raw_prose(raw_summary) or _clean_raw_prose(raw_text)
        if fallback:
            trimmed = fallback[:max_chars].rsplit(" ", 1)[0].rstrip(".,;:") + "."
            selected.append(trimmed)
        else:
            selected.append(
                "Initial international wire dispatches reported this development; further verified details are pending."
            )

    if include_corroboration_note and len(selected) < 5:
        if len(corroborated_sources) >= 1:
            listed = ", ".join(corroborated_sources[:2])
            note = f"Independently reported across multiple outlets including {listed}."
            if current_chars + 1 + len(note) <= max_chars + 70:
                selected.append(note)
        elif _ALLEGATION_OR_DEVELOPING_RE.search(f"{clean_title} {' '.join(selected)}"):
            note = "Includes attributed claims or developing reports pending independent verification."
            if current_chars + 1 + len(note) <= max_chars + 70:
                selected.append(note)

    return " ".join(selected)


def parse_publish_datetime(raw: str | None) -> datetime | None:
    """Parse API or RSS/Atom timestamps into timezone-aware UTC datetimes."""
    if not raw or not raw.strip():
        return None
    value = raw.strip()

    # World News API format: "YYYY-MM-DD HH:MM:SS" (UTC)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        pass

    # RFC 2822 / RSS 2.0 pubDate format (e.g. "Thu, 17 Dec 2026 07:30:00 GMT")
    try:
        rfc_dt = parsedate_to_datetime(value)
        if rfc_dt.tzinfo is None:
            return rfc_dt.replace(tzinfo=timezone.utc)
        return rfc_dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError):
        return None


@dataclass(slots=True)
class _RawCandidate:
    article_id: str
    title: str
    raw_summary: str
    raw_text: str
    url: str
    source_name: str
    source_tier: int
    published_at: datetime
    tokens: frozenset[str]
    corroborated_by: list[str]
    corroborated_texts: list[str] = field(default_factory=list)


def _serialize_articles(articles: list[NewsArticle]) -> str:
    payload = [
        {
            "article_id": a.article_id,
            "title": a.title,
            "summary": a.summary,
            "source": a.source,
            "category_key": a.category_key,
            "category_label": a.category_label,
            "published_at": a.published_at.isoformat(),
            "corroborated_sources": list(a.corroborated_sources),
            "is_reputable": a.is_reputable,
        }
        for a in articles
    ]
    return json.dumps(payload, ensure_ascii=False)


def _deserialize_articles(raw_json: str) -> list[NewsArticle]:
    items = json.loads(raw_json)
    result: list[NewsArticle] = []
    for item in items:
        pub = parse_publish_datetime(item.get("published_at"))
        if pub is None:
            continue
        result.append(
            NewsArticle(
                article_id=str(item["article_id"]),
                title=str(item["title"]),
                summary=str(item["summary"]),
                source=str(item["source"]),
                category_key=str(item["category_key"]),
                category_label=str(item["category_label"]),
                published_at=pub,
                corroborated_sources=tuple(item.get("corroborated_sources") or ()),
                is_reputable=bool(item.get("is_reputable", True)),
            )
        )
    return result


class NewsApiError(Exception):
    """Typed news API exception that never exposes API keys."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind  # "invalid_key" | "rate_limit" | "api_error"
        self.user_message = message


def _local_xml_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def parse_rss_xml(
    xml_text: str,
    *,
    default_publisher: str,
    cutoff: datetime,
    max_utc: datetime,
) -> list[_RawCandidate]:
    """Parse RSS 2.0 or Atom XML feed text into normalized _RawCandidate items."""
    cleaned_xml = xml_text.lstrip("\ufeff").strip()
    if not cleaned_xml:
        return []
    try:
        root = ET.fromstring(cleaned_xml)
    except ET.ParseError:
        return []

    candidates: list[_RawCandidate] = []
    for elem in root.iter():
        elem_tag = _local_xml_tag(elem.tag)
        if elem_tag not in {"item", "entry"}:
            continue

        title_raw = ""
        link_url = ""
        guid_raw = ""
        source_raw = ""
        pub_dt: datetime | None = None
        summary_parts: list[str] = []
        content_parts: list[str] = []

        for child in elem:
            ctag = _local_xml_tag(child.tag)
            ctext = "".join(child.itertext()).strip() if ctag == "title" else (child.text or "").strip()

            if ctag == "title" and ctext and not title_raw:
                title_raw = ctext
            elif ctag == "link":
                rel = child.attrib.get("rel", "alternate").lower()
                href = (child.attrib.get("href") or ctext).strip()
                if href and (not link_url or rel == "alternate"):
                    link_url = href
            elif ctag in {"description", "summary"} and ctext:
                summary_parts.append(ctext)
            elif ctag in {"encoded", "content"} and ctext:
                content_parts.append(ctext)
            elif ctag in {"pubdate", "published", "updated", "date"} and ctext and pub_dt is None:
                pub_dt = parse_publish_datetime(ctext)
            elif ctag in {"guid", "id"} and ctext and not guid_raw:
                guid_raw = ctext
            elif ctag == "source" and ctext and not source_raw:
                source_raw = ctext

        title = _clean_raw_prose(title_raw)
        if not title or is_clickbait_or_junk(title):
            continue
        if pub_dt is None:
            continue
        if pub_dt < cutoff - timedelta(hours=2) or pub_dt > max_utc + timedelta(minutes=15):
            continue

        source_name, tier, is_blocked = extract_publisher_info(
            link_url, source_raw or default_publisher
        )
        if is_blocked:
            continue

        raw_summary = "\n".join(summary_parts)
        raw_text = "\n".join(content_parts)
        if len(_clean_raw_prose(raw_summary)) < 25 and len(_clean_raw_prose(raw_text)) < 40:
            continue

        article_id = hashlib.sha1(
            (link_url or guid_raw or title).encode("utf-8")
        ).hexdigest()[:12]
        candidates.append(
            _RawCandidate(
                article_id=article_id,
                title=title,
                raw_summary=raw_summary,
                raw_text=raw_text,
                url=link_url,
                source_name=source_name,
                source_tier=tier,
                published_at=pub_dt,
                tokens=_significant_tokens(title),
                corroborated_by=[],
            )
        )

    return candidates


class NewsService:
    """Async international news service with SQLite caching, deduplication, and pagination support."""

    def __init__(
        self,
        *,
        api_key: str | None,
        storage: Storage,
        provider: str = "worldnews",
        language: str = "en",
        cache_minutes: int = 15,
        timeout_seconds: float = 15.0,
        http_client: httpx.AsyncClient | None = None,
        enable_rss_fallback: bool = True,
    ) -> None:
        self.api_key = normalize_news_api_key(api_key)
        self.storage = storage
        self.provider = provider.lower().strip() or "worldnews"
        self.language = language.lower().strip() or "en"
        self.cache_ttl = timedelta(minutes=max(1, cache_minutes))
        self.timeout_seconds = timeout_seconds
        self.enable_rss_fallback = enable_rss_fallback

        self._external_client = http_client is not None
        self._client: httpx.AsyncClient | None = http_client
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_live_fetch_mono: dict[str, float] = {}
        self._seen_by_user_cat: dict[tuple[int, str], set[str]] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(self.timeout_seconds),
                headers={
                    "Accept": "application/json, application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                    "User-Agent": "DailyChoresWorldNewsBot/1.0",
                },
            )
        return self._client

    def _effective_provider(self) -> str | None:
        if self.provider == "rss":
            return "rss"
        if self.api_key:
            return self.provider
        if self.enable_rss_fallback:
            return "rss"
        return None

    def reset_refresh_cooldowns(self, chat_id: int | None = None) -> None:
        """Reset seen-story rotation state for a user when refreshing from the main News dashboard."""
        if chat_id is None:
            self._seen_by_user_cat.clear()
            return
        for key in [k for k in self._seen_by_user_cat if k[0] == chat_id]:
            self._seen_by_user_cat.pop(key, None)

    async def close(self) -> None:
        if not self._external_client and self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    def _cache_key(self, category_key: str, language: str, provider_override: str | None = None) -> str:
        active = provider_override or self._effective_provider() or self.provider
        return f"{active}:{language}:{category_key}"

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def record_shown_articles(
        self, chat_id: int, category_key: str, articles: list[NewsArticle]
    ) -> None:
        """Record article IDs currently displayed to a user so Refresh can rotate unseen stories."""
        if not articles:
            return
        bucket = self._seen_by_user_cat.setdefault((chat_id, category_key), set())
        for art in articles:
            bucket.add(art.article_id)

    def _prioritize_unseen_on_refresh(
        self, chat_id: int, category_key: str, articles: list[NewsArticle]
    ) -> list[NewsArticle]:
        seen = self._seen_by_user_cat.get((chat_id, category_key))
        if not seen or len(articles) <= 1:
            return articles
        unseen = [a for a in articles if a.article_id not in seen]
        already_seen = [a for a in articles if a.article_id in seen]
        if not unseen:
            # All cached/fetched items have been seen -> reset cycle cleanly
            self._seen_by_user_cat[(chat_id, category_key)] = set()
            return articles
        return unseen + already_seen

    async def get_category_feed(
        self,
        category_key: str,
        *,
        chat_id: int | None = None,
        force_refresh: bool = False,
        language: str | None = None,
        now_utc: datetime | None = None,
    ) -> NewsFeedResult:
        """Retrieve deduplicated, summarized international news for a category."""
        spec = NEWS_CATEGORIES.get(category_key)
        if spec is None:
            raise KeyError(f"Unknown news category: {category_key}")

        lang = (language or self.language).lower().strip() or "en"
        current_utc = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        effective_provider = self._effective_provider()

        if effective_provider is None:
            return NewsFeedResult(
                category_key=category_key,
                articles=[],
                error_kind="missing_key",
                error_message=(
                    "World News API key is not configured yet. "
                    "Add NEWS_API_KEY to your .env file and restart the bot."
                ),
            )

        c_key = self._cache_key(category_key, lang, provider_override=effective_provider)

        async with self._lock_for(c_key):
            cached = self.storage.get_news_cache(c_key)
            cached_articles: list[NewsArticle] = []
            cached_at: datetime | None = None
            if cached is not None:
                raw_json, fetched_dt = cached
                cached_at = fetched_dt.astimezone(timezone.utc)
                try:
                    cached_articles = _deserialize_articles(raw_json)
                except Exception:
                    cached_articles = []

            cache_fresh = (
                cached_at is not None
                and (current_utc - cached_at) <= self.cache_ttl
            )

            # Protect API quota against rapid burst refresh taps within 20 seconds
            last_mono = self._last_live_fetch_mono.get(c_key, 0.0)
            recently_polled = (time.monotonic() - last_mono) < 20.0

            if (not force_refresh and cache_fresh and cached is not None) or (
                force_refresh and recently_polled and cached_articles
            ):
                ordered = list(cached_articles)
                if force_refresh and chat_id is not None:
                    ordered = self._prioritize_unseen_on_refresh(chat_id, category_key, ordered)
                return NewsFeedResult(
                    category_key=category_key,
                    articles=ordered,
                    from_cache=True,
                    fetched_at=cached_at,
                )

            try:
                fresh_articles = await self._fetch_from_provider(
                    spec, lang, current_utc, provider_name=effective_provider
                )
                self._last_live_fetch_mono[c_key] = time.monotonic()
                self.storage.set_news_cache(
                    c_key, _serialize_articles(fresh_articles), current_utc
                )
                ordered = list(fresh_articles)
                if force_refresh and chat_id is not None:
                    ordered = self._prioritize_unseen_on_refresh(chat_id, category_key, ordered)
                return NewsFeedResult(
                    category_key=category_key,
                    articles=ordered,
                    from_cache=False,
                    fetched_at=current_utc,
                )
            except NewsApiError as exc:
                logger.warning("News API error (%s) on %s: %s", exc.kind, c_key, exc.user_message)
                if cached_articles and exc.kind in {"rate_limit", "api_error"}:
                    ordered = list(cached_articles)
                    if force_refresh and chat_id is not None:
                        ordered = self._prioritize_unseen_on_refresh(
                            chat_id, category_key, ordered
                        )
                    return NewsFeedResult(
                        category_key=category_key,
                        articles=ordered,
                        from_cache=True,
                        stale_cache=True,
                        error_kind=exc.kind,
                        error_message=exc.user_message,
                        fetched_at=cached_at,
                    )
                if (
                    exc.kind == "rate_limit"
                    and effective_provider != "rss"
                    and self.enable_rss_fallback
                ):
                    try:
                        rss_articles = await self._fetch_rss(spec, lang, current_utc)
                        if rss_articles:
                            rss_key = self._cache_key(category_key, lang, provider_override="rss")
                            self.storage.set_news_cache(
                                rss_key, _serialize_articles(rss_articles), current_utc
                            )
                            return NewsFeedResult(
                                category_key=category_key,
                                articles=rss_articles,
                                from_cache=False,
                                fetched_at=current_utc,
                            )
                    except Exception:
                        pass
                return NewsFeedResult(
                    category_key=category_key,
                    articles=[],
                    error_kind=exc.kind,
                    error_message=exc.user_message,
                )
            except Exception as exc:
                safe_err = _scrub_secret(str(exc), self.api_key)
                logger.warning("Unexpected error fetching news for %s: %s", c_key, safe_err)
                if cached_articles:
                    return NewsFeedResult(
                        category_key=category_key,
                        articles=list(cached_articles),
                        from_cache=True,
                        stale_cache=True,
                        error_kind="api_error",
                        error_message="News service is temporarily unreachable; showing cached stories.",
                        fetched_at=cached_at,
                    )
                return NewsFeedResult(
                    category_key=category_key,
                    articles=[],
                    error_kind="api_error",
                    error_message="News service is temporarily unavailable. Please tap Refresh shortly.",
                )

    async def _fetch_from_provider(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
        *,
        provider_name: str | None = None,
    ) -> list[NewsArticle]:
        active = provider_name or self._effective_provider() or self.provider
        if active == "worldnews":
            return await self._fetch_worldnews(spec, lang, now_utc)
        if active == "gnews":
            return await self._fetch_gnews(spec, lang, now_utc)
        if active == "newsdata":
            return await self._fetch_newsdata(spec, lang, now_utc)
        if active == "rss":
            return await self._fetch_rss(spec, lang, now_utc)
        raise NewsApiError("api_error", f"Unsupported news provider '{active}'.")

    async def _fetch_rss(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
    ) -> list[NewsArticle]:
        """Fetch live international stories concurrently from curated Tier-1 RSS/Atom feeds."""
        feeds: list[tuple[str, str]] = []
        if lang in _RSS_FEEDS_BY_LANGUAGE:
            feeds.extend(_RSS_FEEDS_BY_LANGUAGE[lang])
        feeds.extend(_RSS_FEEDS_BY_CATEGORY.get(spec.key, _RSS_FEEDS_BY_CATEGORY["world"]))

        cutoff = now_utc - timedelta(hours=max(spec.lookback_hours, 36))
        client = await self._get_client()

        async def _pull_single_feed(feed_url: str, default_pub: str) -> tuple[bool, list[_RawCandidate]]:
            try:
                resp = await client.get(feed_url)
                if resp.status_code >= 400:
                    return False, []
                items = parse_rss_xml(
                    resp.text,
                    default_publisher=default_pub,
                    cutoff=cutoff,
                    max_utc=now_utc,
                )
                return True, items
            except Exception as exc:
                logger.debug("RSS feed %s unavailable: %s", feed_url, exc)
                return False, []

        results = await asyncio.gather(
            *(_pull_single_feed(url, pub) for url, pub in feeds)
        )
        any_succeeded = any(ok for ok, _ in results)
        if not any_succeeded:
            raise NewsApiError(
                "api_error",
                "Could not connect to international news feeds right now. Please try again shortly.",
            )

        candidates: list[_RawCandidate] = []
        for _, batch in results:
            for item in batch:
                if spec.key == "breaking" and _NON_BREAKING_TRIVIAL_RE.search(item.title):
                    continue
                candidates.append(item)

        return self._finalize_articles(candidates, spec, now_utc)

    async def _request_json(
        self,
        url: str,
        *,
        params: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        client = await self._get_client()
        try:
            response = await client.get(url, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            raise NewsApiError(
                "api_error",
                "The international news server timed out. Please try refreshing in a moment.",
            ) from exc
        except httpx.HTTPError as exc:
            raise NewsApiError(
                "api_error",
                "Could not connect to the news provider right now. Please try again later.",
            ) from exc

        status = response.status_code
        if status in {401, 403}:
            raise NewsApiError(
                "invalid_key",
                "News API authentication failed. Please verify NEWS_API_KEY in your .env file.",
            )
        if status in {402, 429}:
            raise NewsApiError(
                "rate_limit",
                "Daily news API quota or rate limit reached. Please try again after the quota resets.",
            )
        if status >= 500:
            raise NewsApiError(
                "api_error",
                f"News provider is experiencing temporary server issues (HTTP {status}).",
            )
        if status >= 400:
            raise NewsApiError(
                "api_error",
                f"News request could not be completed (HTTP {status}).",
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise NewsApiError("api_error", "Received an invalid response from the news API.") from exc

        if not isinstance(data, dict):
            raise NewsApiError("api_error", "Unexpected payload structure from news API.")
        return data

    async def _fetch_worldnews(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
    ) -> list[NewsArticle]:
        assert self.api_key is not None
        headers = {"x-api-key": self.api_key}

        if spec.key == "breaking":
            candidates = await self._fetch_worldnews_breaking(spec, lang, now_utc, headers)
        else:
            candidates = await self._fetch_worldnews_search(spec, lang, now_utc, headers)

        return self._finalize_articles(candidates, spec, now_utc)

    async def _fetch_worldnews_breaking(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
        headers: dict[str, str],
    ) -> list[_RawCandidate]:
        """Retrieve genuine multi-source breaking developments published within the last 18 hours."""
        country_by_lang = {"en": "gb", "ru": "ru", "uz": "uz"}
        source_country = country_by_lang.get(lang, "us")
        cutoff = now_utc - timedelta(hours=spec.lookback_hours)
        candidates: list[_RawCandidate] = []

        try:
            top_data = await self._request_json(
                "https://api.worldnewsapi.com/top-news",
                params={
                    "source-country": source_country,
                    "language": lang,
                    "headlines-only": "false",
                    "max-news-per-cluster": 4,
                },
                headers=headers,
            )
            clusters = top_data.get("top_news") or []
            if isinstance(clusters, list):
                for cluster in clusters:
                    cluster_items = (cluster or {}).get("news") or []
                    if not isinstance(cluster_items, list) or not cluster_items:
                        continue
                    parsed_cluster: list[_RawCandidate] = []
                    for raw_item in cluster_items:
                        cand = self._parse_worldnews_item(raw_item, cutoff=cutoff, max_utc=now_utc)
                        if cand is None:
                            continue
                        if _NON_BREAKING_TRIVIAL_RE.search(cand.title):
                            continue
                        parsed_cluster.append(cand)

                    if not parsed_cluster:
                        continue

                    # Pick highest-tier reputable article as cluster representative
                    parsed_cluster.sort(
                        key=lambda c: (c.source_tier, len(c.raw_text), c.published_at),
                        reverse=True,
                    )
                    lead = parsed_cluster[0]
                    other_sources = []
                    for other in parsed_cluster[1:]:
                        if other.source_name != lead.source_name and other.source_name not in other_sources:
                            other_sources.append(other.source_name)
                    lead.corroborated_by.extend(other_sources)
                    candidates.append(lead)
        except NewsApiError as exc:
            if exc.kind in {"invalid_key", "rate_limit"}:
                raise
            logger.info("top-news fallback to search-news for breaking (%s)", exc.user_message)

        if len(candidates) < 5:
            supplemental = await self._fetch_worldnews_search(spec, lang, now_utc, headers)
            for item in supplemental:
                if not _NON_BREAKING_TRIVIAL_RE.search(item.title):
                    candidates.append(item)

        return candidates

    async def _fetch_worldnews_search(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
        headers: dict[str, str],
    ) -> list[_RawCandidate]:
        earliest = now_utc - timedelta(hours=spec.lookback_hours)
        params: dict[str, Any] = {
            "language": lang,
            "earliest-publish-date": earliest.strftime("%Y-%m-%d %H:%M:%S"),
            "latest-publish-date": now_utc.strftime("%Y-%m-%d %H:%M:%S"),
            "sort": "publish-time",
            "sort-direction": "DESC",
            "number": 30,
        }
        if spec.worldnews_categories:
            params["categories"] = spec.worldnews_categories

        query_text = spec.keywords_by_lang.get(lang) or spec.keywords_by_lang.get("en", "")
        if query_text and spec.key != "latest":
            params["text"] = query_text

        data = await self._request_json(
            "https://api.worldnewsapi.com/search-news",
            params=params,
            headers=headers,
        )
        raw_list = data.get("news") or []

        # Fallback: if strict keyword + category filter returned 0 results in a language, retry category-only
        if not raw_list and "text" in params and spec.worldnews_categories:
            fallback_params = dict(params)
            fallback_params.pop("text", None)
            data = await self._request_json(
                "https://api.worldnewsapi.com/search-news",
                params=fallback_params,
                headers=headers,
            )
            raw_list = data.get("news") or []

        candidates: list[_RawCandidate] = []
        if isinstance(raw_list, list):
            for raw_item in raw_list:
                cand = self._parse_worldnews_item(raw_item, cutoff=earliest, max_utc=now_utc)
                if cand is not None:
                    candidates.append(cand)
        return candidates

    def _parse_worldnews_item(
        self,
        raw: Any,
        *,
        cutoff: datetime,
        max_utc: datetime,
    ) -> _RawCandidate | None:
        if not isinstance(raw, dict):
            return None
        title = _clean_raw_prose(str(raw.get("title") or ""))
        if not title or is_clickbait_or_junk(title):
            return None

        pub_dt = parse_publish_datetime(str(raw.get("publish_date") or ""))
        if pub_dt is None:
            return None
        if pub_dt < cutoff - timedelta(hours=2) or pub_dt > max_utc + timedelta(minutes=15):
            return None

        url = str(raw.get("url") or "").strip()
        source_name, tier, is_blocked = extract_publisher_info(url)
        if is_blocked:
            return None

        raw_summary = str(raw.get("summary") or "")
        raw_text = str(raw.get("text") or "")
        if len(_clean_raw_prose(raw_summary)) < 25 and len(_clean_raw_prose(raw_text)) < 50:
            return None

        raw_id = str(raw.get("id") or "")
        article_id = raw_id or hashlib.sha1((url or title).encode("utf-8")).hexdigest()[:12]
        tokens = _significant_tokens(title)

        return _RawCandidate(
            article_id=article_id,
            title=title,
            raw_summary=raw_summary,
            raw_text=raw_text,
            url=url,
            source_name=source_name,
            source_tier=tier,
            published_at=pub_dt,
            tokens=tokens,
            corroborated_by=[],
        )

    async def _fetch_gnews(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
    ) -> list[NewsArticle]:
        assert self.api_key is not None
        headers = {"X-Api-Key": self.api_key}
        cutoff = now_utc - timedelta(hours=max(spec.lookback_hours, 36))
        query = spec.keywords_by_lang.get(lang) or spec.keywords_by_lang.get("en", "")

        if spec.key in {"world", "latest", "sports", "tech", "science"}:
            url = "https://gnews.io/api/v4/top-headlines"
            params: dict[str, Any] = {"category": spec.gnews_category, "lang": lang, "max": 25}
        else:
            url = "https://gnews.io/api/v4/search"
            params = {"q": query, "lang": lang, "sortby": "publishedAt", "max": 25}

        data = await self._request_json(url, params=params, headers=headers)
        candidates: list[_RawCandidate] = []
        for raw in data.get("articles") or []:
            if not isinstance(raw, dict):
                continue
            title = _clean_raw_prose(str(raw.get("title") or ""))
            if not title or is_clickbait_or_junk(title):
                continue
            pub_dt = parse_publish_datetime(str(raw.get("publishedAt") or ""))
            if pub_dt is None or pub_dt < cutoff:
                continue
            art_url = str(raw.get("url") or "")
            src_obj = raw.get("source") if isinstance(raw.get("source"), dict) else {}
            src_name, tier, blocked = extract_publisher_info(
                art_url, str(src_obj.get("name") or "")
            )
            if blocked:
                continue
            desc = str(raw.get("description") or "")
            content = str(raw.get("content") or "")
            aid = hashlib.sha1((art_url or title).encode("utf-8")).hexdigest()[:12]
            candidates.append(
                _RawCandidate(
                    article_id=aid,
                    title=title,
                    raw_summary=desc,
                    raw_text=content,
                    url=art_url,
                    source_name=src_name,
                    source_tier=tier,
                    published_at=pub_dt,
                    tokens=_significant_tokens(title),
                    corroborated_by=[],
                )
            )
        return self._finalize_articles(candidates, spec, now_utc)

    async def _fetch_newsdata(
        self,
        spec: NewsCategorySpec,
        lang: str,
        now_utc: datetime,
    ) -> list[NewsArticle]:
        assert self.api_key is not None
        headers = {"X-ACCESS-KEY": self.api_key}
        cutoff = now_utc - timedelta(hours=max(spec.lookback_hours, 48))
        params: dict[str, Any] = {
            "language": lang,
            "category": spec.newsdata_category,
        }
        if spec.key in {"economy", "conflicts"}:
            params["q"] = spec.keywords_by_lang.get(lang) or spec.keywords_by_lang["en"]

        data = await self._request_json(
            "https://newsdata.io/api/1/latest",
            params=params,
            headers=headers,
        )
        candidates: list[_RawCandidate] = []
        for raw in data.get("results") or []:
            if not isinstance(raw, dict):
                continue
            title = _clean_raw_prose(str(raw.get("title") or ""))
            if not title or is_clickbait_or_junk(title):
                continue
            pub_dt = parse_publish_datetime(str(raw.get("pubDate") or ""))
            if pub_dt is None or pub_dt < cutoff:
                continue
            art_url = str(raw.get("link") or "")
            src_name, tier, blocked = extract_publisher_info(
                art_url, str(raw.get("source_name") or raw.get("source_id") or "")
            )
            if blocked:
                continue
            desc = str(raw.get("description") or "")
            content = str(raw.get("content") or "")
            if content.upper().startswith("ONLY AVAILABLE IN PAID PLANS"):
                content = ""
            aid = str(raw.get("article_id") or hashlib.sha1((art_url or title).encode("utf-8")).hexdigest()[:12])
            candidates.append(
                _RawCandidate(
                    article_id=aid,
                    title=title,
                    raw_summary=desc,
                    raw_text=content,
                    url=art_url,
                    source_name=src_name,
                    source_tier=tier,
                    published_at=pub_dt,
                    tokens=_significant_tokens(title),
                    corroborated_by=[],
                )
            )
        return self._finalize_articles(candidates, spec, now_utc)

    def _finalize_articles(
        self,
        candidates: list[_RawCandidate],
        spec: NewsCategorySpec,
        now_utc: datetime,
    ) -> list[NewsArticle]:
        if not candidates:
            return []

        if spec.key in {"world", "breaking", "politics", "conflicts"}:
            non_sports = [c for c in candidates if not _PURE_SPORTS_HEADLINE_RE.search(c.title)]
            if len(non_sports) >= 3:
                candidates = non_sports

        # Topical relevance filter (when English or matching terms exist)
        if spec.relevance_terms:
            relevant = [
                c
                for c in candidates
                if any(
                    term in f"{c.title} {c.raw_summary} {c.raw_text[:500]}".lower()
                    for term in spec.relevance_terms
                )
            ]
            if len(relevant) >= 3 or self.language == "en":
                candidates = relevant if relevant else candidates

        # Deduplicate stories across different URLs & collect multi-source confirmation
        seen_urls: set[str] = set()
        seen_titles: set[str] = set()
        clusters: list[_RawCandidate] = []

        # Process higher-reputation and newer articles first so cluster representative is highest quality
        candidates.sort(
            key=lambda c: (c.source_tier, c.published_at),
            reverse=True,
        )

        for cand in candidates:
            norm_url = cand.url.split("?")[0].rstrip("/").lower() if cand.url else ""
            norm_title = re.sub(r"\W+", " ", cand.title.lower()).strip()
            if (norm_url and norm_url in seen_urls) or norm_title in seen_titles:
                continue

            matched_cluster: _RawCandidate | None = None
            for existing in clusters:
                if _is_same_story(cand.tokens, existing.tokens):
                    matched_cluster = existing
                    break

            if matched_cluster is not None:
                if (
                    cand.source_name != matched_cluster.source_name
                    and cand.source_name not in matched_cluster.corroborated_by
                ):
                    matched_cluster.corroborated_by.append(cand.source_name)
                extra_prose = f"{cand.raw_summary} {cand.raw_text}".strip()
                if extra_prose and len(matched_cluster.corroborated_texts) < 3:
                    matched_cluster.corroborated_texts.append(extra_prose)
                continue

            if norm_url:
                seen_urls.add(norm_url)
            seen_titles.add(norm_title)
            clusters.append(cand)

        # Final ordering rules per category
        if spec.key == "latest":
            # Strictly newest publication date first
            clusters.sort(key=lambda c: c.published_at, reverse=True)
        elif spec.key in {"breaking", "conflicts"}:
            # Multi-source confirmed & reputable recent developments prioritized, while staying fresh
            def _breaking_rank(c: _RawCandidate) -> tuple[int, int, float]:
                age_hours = max(0.0, (now_utc - c.published_at).total_seconds() / 3600.0)
                multi_source_bonus = 1 if len(c.corroborated_by) >= 1 else 0
                reputable_bonus = 1 if c.source_tier >= 1 else 0
                score = multi_source_bonus * 2 + reputable_bonus - int(age_hours // 6)
                return (score, c.source_tier, c.published_at.timestamp())

            clusters.sort(key=_breaking_rank, reverse=True)
        else:
            # Newest first, preferring reputable international publishers over unknown blogs
            clusters.sort(
                key=lambda c: (1 if c.source_tier >= 1 else 0, c.published_at.timestamp()),
                reverse=True,
            )

        show_corroboration = spec.key in {"breaking", "conflicts"}
        articles: list[NewsArticle] = []
        for item in clusters[:25]:
            corroborated = tuple(item.corroborated_by[:3])
            combined_text = item.raw_text
            if item.corroborated_texts:
                combined_text = "\n".join([item.raw_text, *item.corroborated_texts]).strip()
            summary = synthesize_neutral_summary(
                title=item.title,
                raw_summary=item.raw_summary,
                raw_text=combined_text,
                corroborated_sources=corroborated,
                include_corroboration_note=show_corroboration,
            )
            articles.append(
                NewsArticle(
                    article_id=item.article_id,
                    title=item.title,
                    summary=summary,
                    source=item.source_name,
                    category_key=spec.key,
                    category_label=spec.short_label,
                    published_at=item.published_at,
                    corroborated_sources=corroborated,
                    is_reputable=item.source_tier >= 1,
                )
            )
        return articles
