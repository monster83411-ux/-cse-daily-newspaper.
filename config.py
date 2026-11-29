"""config.py - ALL settings live here. Change things here, not in other files."""

import os

# ---- Secrets (read from environment variables; never typed into code) ----
RECIPIENT_EMAIL = os.environ.get("RECIPIENT_EMAIL", "")
GMAIL_USER = os.environ.get("GMAIL_USER", "")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")  # GitHub gives this automatically
HEALTHCHECK_URL = os.environ.get(
    "HEALTHCHECK_URL", ""
).strip()  # optional heartbeat monitor


# ---- AI models, tried in this order (first one that works wins) ----
# Model names change over time. You can change them WITHOUT editing code:
# GitHub > Settings > Secrets and variables > Actions > Variables tab >
# New variable named GEMINI_MODELS (or OPENROUTER_MODELS), value = names separated by commas.
# Check current names: https://ai.google.dev/gemini-api/docs/models
def _names(var, default):
    given = [x.strip() for x in os.environ.get(var, "").split(",") if x.strip()]
    return given or default


def _flag(var, default):
    """Read an on/off switch from a GitHub Variable. Empty or unknown text = keep the default."""
    raw = os.environ.get(var, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _number(var, default):
    """Read a whole number from a GitHub Variable. Empty or not a number = keep the default."""
    try:
        return int(os.environ.get(var, "").strip())
    except ValueError:
        return default


GEMINI_MODELS = _names(
    "GEMINI_MODELS",
    ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"],
)
# "openrouter/free" is OpenRouter's router: it picks a working free model for each request.
OPENROUTER_MODELS = _names("OPENROUTER_MODELS", ["openrouter/free"])

# ---- Newspaper rules ----
SEEN_DAYS = 4  # do not repeat a story seen in the last N days
PER_SOURCE_CAP = 8  # take at most this many items from one source
# Hacker News job posts are kept only if they mention one of these words
JOB_KEYWORDS = (
    r"engineer|developer|software|backend|front.?end|full.?stack|devops|sre|"
    r"machine learning|\bml\b|\bai\b|data|security|intern|platform|infrastructure|mobile|cloud"
)
# Sources that are social posts, not news. A story whose source name is EXACTLY one of these
# (lower-case letters here) is dropped.
BAD_SOURCES = (
    "instagram",
    "facebook",
    "tiktok",
    "pinterest",
    "twitter",
    "x",
    "x (formerly twitter)",
    "threads",
)
SECTIONS = [  # the order they appear in the newspaper
    "Companies & Products",
    "Layoffs & Industry Moves",
    "Jobs & Internships",
    "Free Tools & Student Offers",
    "New Inventions & Research",
    "Trending GitHub Repositories",
    "Community Buzz (Social)",
]
MAX_STORIES = {  # max stories per section (default 5)
    "Jobs & Internships": 8,
    "Trending GitHub Repositories": 6,
    "Community Buzz (Social)": 6,
}
SORT_BY_SCORE = {"Trending GitHub Repositories", "Community Buzz (Social)"}

# ---- UPDATE 3: detailed stories, pictures, "what may happen next" ----
# Every switch below can be changed WITHOUT editing code: GitHub > Settings > Secrets and
# variables > Actions > Variables tab > New variable (name exactly as written, value true/false
# or a number). daily.yml already passes them to the program.
SHORT_MODE = _flag(
    "SHORT_MODE", False
)  # true = old short 2-3 sentence paper (saves AI quota)
IMPACT_ENABLED = _flag(
    "IMPACT_ENABLED", True
)  # the "What may happen next" analysis block
ENABLE_IMAGES = _flag("ENABLE_IMAGES", True)  # pictures for important stories
ENABLE_LOGO_FALLBACK = _flag(
    "ENABLE_LOGO_FALLBACK", True
)  # Wikipedia picture if the article has none
RESOLVE_GOOGLE_NEWS = _flag(
    "RESOLVE_GOOGLE_NEWS", True
)  # find the real article behind Google News links
MAX_IMAGES_PER_PAPER = _number("MAX_IMAGES_PER_PAPER", 8)  # whole paper
IMAGES_PER_SECTION = 2  # at most this many pictures in one section
LOGO_MAX = 3  # at most this many Wikipedia fallback pictures per paper

MAX_ENRICH = 40  # read the real article for at most this many items
ENRICH_CHARS = 5000  # keep this many characters of article text for the AI to use
ENRICH_MIN_CHARS = (
    250  # article text shorter than this is ignored (menus, cookie banners)
)
BATCH_SIZE = (
    5  # stories per AI request (small batches = shorter answers = fewer broken replies)
)
BODY_MAX_CHARS = (
    2400  # longest story text (about 350 words, in up to 3 short paragraphs)
)
IMPACT_MAX_CHARS = 700  # longest "what may happen next" text
DECK_MAX_CHARS = 220  # longest one-sentence "deck" under a headline
BRIEF_MAX_CHARS = 380  # a story with less text than this (and no picture or analysis) becomes a byte-sized brief
PLAIN_MAX_CHARS = 450  # longest text when we show the original words (no AI)
LEAD_PER_SECTION = (
    {  # 1 = the section opens with a big lead story (default), 0 = no lead story
        "Trending GitHub Repositories": 0,
    }
)
KEY_NUMBERS_ENABLED = _flag("KEY_NUMBERS_ENABLED", True)  # the "Day in numbers" panel
FULL_MASTHEAD_EVERY_PAGE = _flag(
    "FULL_MASTHEAD_EVERY_PAGE", True
)  # newspaper look: big title on every page
BODY_FONT_PT = 7.6  # size of the story text in the four-column grid (bigger = easier to read, longer paper)
SECTION_TAGLINES = {  # the small italic line on the right of each black section bar
    "Companies & Products": "launches, deals and the companies behind them",
    "Layoffs & Industry Moves": "jobs, hiring and what it means for engineers",
    "Jobs & Internships": "openings and programmes for students and freshers",
    "Free Tools & Student Offers": "free software, courses and scholarships",
    "New Inventions & Research": "new ideas from labs, chips and code",
    "Trending GitHub Repositories": "new open-source projects getting attention",
    "Community Buzz (Social)": "what developers are reading and discussing",
}

# ---- Time, size and politeness limits (keep the free GitHub run short) ----
FETCH_WORKERS = 8  # pages/pictures downloaded at the same time
PAGE_TIMEOUT = 10  # seconds to wait for one article page
PAGE_MAX_BYTES = 1_500_000  # read at most this much of one page
IMAGE_TIMEOUT = 5  # seconds to wait for one picture (requirement: 3-5 s)
IMAGE_MAX_BYTES = 4_000_000  # bigger pictures are skipped
IMAGE_MIN_WIDTH, IMAGE_MIN_HEIGHT = (
    300,
    160,
)  # smaller pictures are logos/icons: skipped
IMAGE_MAX_WIDTH = (
    720  # pixels kept in the PDF (about 2x the printed size, so it stays sharp)
)
GNEWS_MAX = 30  # resolve at most this many Google News links
GNEWS_INTERVAL = 1  # seconds between Google News requests (be polite, avoid HTTP 429)
AI_BUDGET_MINUTES = 9  # after this many minutes the rest of the paper uses plain text
PDF_MAX_MB = (
    8  # if the PDF is bigger, it is rebuilt without pictures (e-mail stays reliable)
)

if SHORT_MODE:  # ONE switch that turns every heavy feature off
    IMPACT_ENABLED = ENABLE_IMAGES = ENABLE_LOGO_FALLBACK = RESOLVE_GOOGLE_NEWS = False
    KEY_NUMBERS_ENABLED = False
    ENRICH_CHARS, BODY_MAX_CHARS, BATCH_SIZE = 700, 700, 8


def gnews(query):
    """Build a Google News search address (RSS feed, India edition)."""
    from urllib.parse import quote_plus

    return (
        "https://news.google.com/rss/search?q="
        + quote_plus(query + " when:2d")
        + "&hl=en-IN&gl=IN&ceid=IN:en"
    )


# ---- Where news comes from ----
# Each line: (section, kind, address, label, hours_back)
# The last number = ignore news older than that many hours (30 = 24h + slack for late runs).
# kind: rss | gnews (Google News search) | hn_top | hn_jobs | devto | github
PRODUCTS, LAYOFFS, JOBS, FREE, RESEARCH, GITHUB, BUZZ = SECTIONS
# fmt: off
SOURCES = [
    (PRODUCTS, "rss", "https://techcrunch.com/feed/", "TechCrunch", 30),
    (PRODUCTS, "rss", "https://feeds.arstechnica.com/arstechnica/technology-lab", "Ars Technica", 30),
    (PRODUCTS, "rss", "https://www.theverge.com/rss/index.xml", "The Verge", 30),
    (LAYOFFS, "gnews", gnews("tech layoffs software engineers"), "Google News", 48),
    (LAYOFFS, "gnews", gnews("IT company layoffs hiring freeze"), "Google News", 48),
    (JOBS, "gnews", gnews("software engineering internship students hiring"), "Google News", 72),
    (JOBS, "gnews", gnews("freshers hiring software developer India"), "Google News", 72),
    (JOBS, "gnews", gnews("off campus drive freshers software engineer"), "Google News", 72),
    (JOBS, "gnews", gnews("internship stipend engineering students India"), "Google News", 72),
    (JOBS, "hn_jobs", "", "Hacker News Jobs", 168),
    (FREE, "gnews", gnews('"free for students" OR "free tier" developers'), "Google News", 96),
    (FREE, "gnews", gnews("free course OR free certification computer science"), "Google News", 96),
    (RESEARCH, "rss", "https://arstechnica.com/ai/feed/", "Ars Technica AI", 48),
    (RESEARCH, "gnews", gnews("computer science research breakthrough chip quantum AI"), "Google News", 72),
    (GITHUB, "github", "", "GitHub", 0),
    (BUZZ, "hn_top", "", "Hacker News", 48),
    (BUZZ, "devto", "", "DEV Community", 48),
    (BUZZ, "rss", "https://lobste.rs/rss", "Lobsters", 48),
]
# fmt: on
