"""sources.py - collects raw news and removes duplicates."""

import datetime as dt
import html
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from urllib.parse import urlparse

import feedparser
import requests

import config
import images
import web

UTC = dt.timezone.utc
HEADERS = {"User-Agent": "CSE-Daily-Newspaper/2.0 (student project)"}
# Pages that are only a login wall, a social post or a video: reading them gives no article text.
NO_READ_HOSTS = (
    "news.ycombinator.com", "github.com", "instagram.com", "facebook.com", "tiktok.com",
    "x.com", "twitter.com", "linkedin.com", "pinterest.com", "youtube.com", "youtu.be", "t.me",
)  # fmt: skip
HN = "https://hacker-news.firebaseio.com/v0"
SEEN_FILE = "seen.json"


# ---------- small helpers ----------
def http_get(url, params=None, headers=None, tries=3, timeout=20):
    """Download a web address. Retries up to 3 times, waiting 1s, 2s between tries."""
    h = dict(HEADERS)
    if headers:
        h.update(headers)
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=h, timeout=timeout)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(2**i)


def clean_text(s, limit=400):
    """Remove HTML tags, fix &amp; style codes, squeeze spaces, cut to a limit."""
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0] + "..."
    return s


def make_item(
    section,
    title,
    summary,
    link,
    source,
    published,
    score=0,
    image_url="",
    image_alt="",
):
    return {
        "section": section,
        "title": clean_text(title, 200),
        "summary": clean_text(summary, 400),
        "link": link,
        "source": source,
        "published": published,
        "score": score,
        "image_url": image_url or "",
        "image_alt": image_alt or "",
    }


def _when(entry):
    tm = entry.get("published_parsed") or entry.get("updated_parsed")
    return dt.datetime(*tm[:6], tzinfo=UTC) if tm else dt.datetime.now(UTC)


# ---------- one fetcher per kind of source ----------
def parse_feed(content, section, label, hours, gnews=False):
    """Turn raw RSS/XML text into a list of items (kept separate so it is easy to test)."""
    cutoff = dt.datetime.now(UTC) - dt.timedelta(hours=hours)
    items = []
    for e in feedparser.parse(content).entries[:40]:
        published = _when(e)
        if published < cutoff:
            continue
        title, summary, source = e.get("title", ""), e.get("summary", ""), label
        if (
            gnews
        ):  # Google News: "Headline - Publisher"; its summary just repeats the title
            source = (e.get("source") or {}).get("title") or label
            if title.endswith(" - " + source):
                title = title[: -len(source) - 3]
            summary = ""
        items.append(
            make_item(section, title, summary, e.get("link", ""), source, published)
        )
    return items[: config.PER_SOURCE_CAP]


def fetch_rss(section, url, label, hours, gnews=False):
    return parse_feed(http_get(url).content, section, label, hours, gnews)


def fetch_gnews(section, url, label, hours):
    return fetch_rss(section, url, label, hours, gnews=True)


def fetch_hn(section, url, label, hours, kind="top"):
    ids = http_get(
        f"{HN}/{'topstories' if kind == 'top' else 'jobstories'}.json"
    ).json()[:25]
    cutoff = dt.datetime.now(UTC) - dt.timedelta(hours=hours)
    items = []
    for i in ids:
        try:
            d = http_get(f"{HN}/item/{i}.json").json()
        except requests.RequestException:
            continue
        if not d or d.get("dead") or d.get("deleted"):
            continue
        published = dt.datetime.fromtimestamp(d.get("time", 0), UTC)
        if published < cutoff:
            continue
        if kind == "jobs" and not re.search(
            config.JOB_KEYWORDS, d.get("title", ""), re.I
        ):
            continue  # not an engineering job
        link = d.get("url") or f"https://news.ycombinator.com/item?id={i}"
        if kind == "top":
            summary = f"Hacker News post with {d.get('score', 0)} points and {d.get('descendants', 0)} comments."
        else:
            summary = d.get("text") or "Job post from the Hacker News jobs board."
        items.append(
            make_item(
                section,
                d.get("title", ""),
                summary,
                link,
                label,
                published,
                d.get("score", 0),
            )
        )
        if len(items) >= config.PER_SOURCE_CAP:
            break
    return items


def fetch_hn_top(section, url, label, hours):
    return fetch_hn(section, url, label, hours, "top")


def fetch_hn_jobs(section, url, label, hours):
    return fetch_hn(section, url, label, hours, "jobs")


def fetch_devto(section, url, label, hours):
    data = http_get(
        "https://dev.to/api/articles", params={"top": 1, "per_page": 10}
    ).json()
    items = []
    for a in data:
        published = dt.datetime.fromisoformat(
            a["published_timestamp"].replace("Z", "+00:00")
        )
        items.append(
            make_item(
                section,
                a["title"],
                a.get("description", ""),
                a["url"],
                label,
                published,
                a.get("public_reactions_count", 0),
                a.get("cover_image") or "",
            )
        )
    return items[: config.PER_SOURCE_CAP]


def fetch_github(section, url, label, hours):
    """GitHub has no official 'trending' list, so we ask: which NEW repos got most stars this week?
    We return ALL of them (not only the first 8): the same top repos stay on top for days, and
    pick_items() must be able to skip the ones already printed and reach the new ones.
    """
    since = (dt.datetime.now(UTC) - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    headers = {"Accept": "application/vnd.github+json"}
    if config.GITHUB_TOKEN:
        headers["Authorization"] = "Bearer " + config.GITHUB_TOKEN
    r = http_get(
        "https://api.github.com/search/repositories",
        headers=headers,
        params={
            "q": f"created:>{since} stars:>20",
            "sort": "stars",
            "order": "desc",
            "per_page": 30,
        },
    )
    items = []
    for repo in r.json().get("items", []):
        text = (
            f"{repo.get('description') or 'No description given.'} "
            f"Main language: {repo.get('language') or 'not stated'}. "
            f"Stars so far: {repo.get('stargazers_count', 0)}."
        )
        topics = [t for t in (repo.get("topics") or []) if isinstance(t, str)][:6]
        if topics:
            text += f" Topics: {', '.join(topics)}."
        spdx = (repo.get("license") or {}).get("spdx_id")
        if spdx and spdx != "NOASSERTION":
            text += f" Licence: {spdx}."
        if repo.get("forks_count"):
            text += f" Forks: {repo['forks_count']}."
        published = dt.datetime.fromisoformat(repo["created_at"].replace("Z", "+00:00"))
        items.append(
            make_item(
                section,
                repo["full_name"],
                text,
                repo["html_url"],
                "GitHub",
                published,
                repo.get("stargazers_count", 0),
            )
        )
    return items


FETCHERS = {
    "rss": fetch_rss,
    "gnews": fetch_gnews,
    "hn_top": fetch_hn_top,
    "hn_jobs": fetch_hn_jobs,
    "devto": fetch_devto,
    "github": fetch_github,
}


def collect_all():
    """Visit every source. One broken source must never stop the others."""
    by_section = {s: [] for s in config.SECTIONS}
    worked, failed = 0, 0
    for section, kind, arg, label, hours in config.SOURCES:
        try:
            got = FETCHERS[kind](section, arg, label, hours)
            by_section[section] += got
            worked += 1
            print(f"  OK     {label:<18} {section:<30} {len(got)} items")
        except (
            Exception
        ) as e:  # noqa: BLE001 - we really do want to catch everything here
            failed += 1
            print(
                f"  FAILED {label:<18} {section:<30} {type(e).__name__}: {str(e)[:80]}"
            )
    return by_section, worked, failed


# ---------- real article text + picture address (so the AI has facts, not just a headline) ----------
def _host_of(link):
    return urlparse(link).netloc.lower().split(":")[0]


def _readable(item):
    host = _host_of(item["link"])
    if not host or host == "news.google.com":
        return False
    return not any(host == h or host.endswith("." + h) for h in NO_READ_HOSTS)


def resolve_google_links(items):
    """Google News links are redirect pages. Ask the googlenewsdecoder library for the real article
    address and replace the link. Polite (1 s apart), in groups of 10, and it stops early if Google
    refuses (HTTP 429). Returns how many links were resolved. Never raises."""
    targets = [it for it in items if _host_of(it["link"]) == "news.google.com"][
        : config.GNEWS_MAX
    ]
    if not targets:
        return 0
    try:
        from googlenewsdecoder import gnewsdecoder
    except ImportError:
        print("  (googlenewsdecoder not installed - Google News stories stay short)")
        return 0
    done = 0
    for start in range(0, len(targets), 10):
        group = targets[start : start + 10]
        try:
            results = gnewsdecoder(
                [it["link"] for it in group], interval=config.GNEWS_INTERVAL, timeout=10
            )
        except (
            Exception
        ) as e:  # noqa: BLE001 - a Google change must never stop the paper
            print(
                f"  Google News decoder failed ({type(e).__name__}); stories stay short"
            )
            break
        if isinstance(results, dict):
            results = [results]
        got = 0
        for it, res in zip(group, results):
            url = (
                res.get("decoded_url")
                if isinstance(res, dict) and res.get("success")
                else ""
            )
            if (
                url
                and url.startswith(("http://", "https://"))
                and _host_of(url) != "news.google.com"
            ):
                it["link"] = url
                got += 1
        done += got
        if got == 0:  # Google is refusing: do not keep knocking
            print(
                "  Google News decoder got nothing for a group - stopping (maybe HTTP 429)"
            )
            break
    return done


def read_page(item):
    """Download one article. Returns (article_text, picture_address, picture_caption) or None. Never raises."""
    if not _readable(item):
        return None
    try:
        page = web.safe_get(
            item["link"],
            timeout=config.PAGE_TIMEOUT,
            max_bytes=config.PAGE_MAX_BYTES,
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
    except Exception:  # noqa: BLE001 - a broken page must never stop the paper
        return None
    if page.content_type and "html" not in page.content_type:
        return None
    text = None
    try:
        import trafilatura

        text = trafilatura.extract(
            page.content, url=page.url, include_comments=False, include_tables=False
        )
    except (
        Exception
    ):  # noqa: BLE001 - library missing or page unreadable: keep the short text
        text = None
    image = alt = None
    if config.ENABLE_IMAGES:
        image = images.image_url_from_html(page.text, page.url)
        alt = images.image_alt_from_html(page.text) if image else ""
    return text, image, alt


def enrich_items(picked, limit=None):
    """For the chosen items: (1) find the real article behind Google News links, (2) download each
    article (8 at the same time), keep up to ENRICH_CHARS characters of its text, and (3) note the
    article's own picture address. Returns how many items got more text. Never stops the run.
    """
    limit = config.MAX_ENRICH if limit is None else limit
    items = [it for group in picked.values() for it in group][:limit]
    if config.RESOLVE_GOOGLE_NEWS:
        print(f"  resolved {resolve_google_links(items)} Google News links")
    todo = [it for it in items if _readable(it)]
    with ThreadPoolExecutor(max_workers=config.FETCH_WORKERS) as pool:
        results = list(pool.map(read_page, todo))
    done = 0
    for it, res in zip(todo, results):
        if not res:
            continue
        text, image, alt = res
        if (
            text
            and len(text) >= config.ENRICH_MIN_CHARS
            and len(text) > len(it["summary"]) + 80
        ):
            it["summary"] = clean_text(text, config.ENRICH_CHARS)
            done += 1
        if image and not it.get("image_url"):
            it["image_url"] = image
            it["image_alt"] = alt or ""
    return done


# ---------- duplicates ----------
def norm(title):
    return re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()


def is_similar(a, b):
    return a == b or SequenceMatcher(None, a, b).ratio() >= 0.8


def load_seen():
    """seen.json looks like {"2026-11-19": ["title one", ...]}. Returns (dict, flat list)."""
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    cutoff = (dt.date.today() - dt.timedelta(days=config.SEEN_DAYS)).isoformat()
    data = {d: t for d, t in data.items() if d >= cutoff}
    return data, [t for titles in data.values() for t in titles]


def save_seen(data, day, new_titles):
    data[day] = sorted(set(data.get(day, []) + new_titles))
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)


def pick_items(items, section, seen_titles):
    """Sort, drop repeats (today's and earlier days'), keep only the best few."""
    if section in config.SORT_BY_SCORE:
        items = sorted(items, key=lambda x: x["score"], reverse=True)
    else:
        items = sorted(items, key=lambda x: x["published"], reverse=True)
    kept, kept_keys = [], []
    for it in items:
        key = norm(it["title"])
        if (
            it["source"].strip().lower() in config.BAD_SOURCES
        ):  # a social post is not news
            continue
        if not key or any(is_similar(key, k) for k in kept_keys + seen_titles):
            continue
        kept.append(it)
        kept_keys.append(key)
    return kept[: config.MAX_STORIES.get(section, 5)]


# ---------- fake data so you can test without internet or keys ----------
def demo_items():
    now = dt.datetime.now(UTC)

    def d(section, title, text, source="Demo Source", image="", alt=""):
        it = make_item(
            section,
            "DEMO: " + title,
            text,
            "https://example.com/demo",
            source,
            now,
            50,
            image,
            alt,
        )
        it["summary"] = clean_text(
            text, config.ENRICH_CHARS
        )  # demo texts are longer than a feed summary
        return it

    editor_text = (
        "Acme Corp released a new code editor called AcmeCode. It is free for students. "
        "It supports 12 languages and runs inside the browser. The company says the editor "
        "starts in two seconds on a normal laptop. Teachers can share a class folder with "
        "all students. The first version works with Python, Java and C. Acme Corp also "
        "published a short guide for beginners. The guide explains how to write a first program "
        "and how to fix common mistakes. The company will add more languages later. "
        "In a test, 85% of new users finished a first program on day one. "
        "Students can sign in with a college e-mail address. The editor saves every change "
        "automatically, so work is not lost when a laptop shuts down. Acme Corp says it built the "
        "editor after talking to teachers who wanted a simple tool for large classes. "
        "Some teachers said that installing software on every computer takes too much time. "
        "A browser editor needs no installation. The company also said that all code stays "
        "private to the student and the class teacher. Early users praised the quick start. "
        "Some users asked for a dark theme and for more languages. Acme Corp said it will "
        "read all feedback before it plans the next version."
    )
    layoff_text = (
        "Example Tech said it will lay off 500 workers to focus on AI projects. The company "
        "will move money from older products to new AI tools. Managers told staff about the "
        "plan in an e-mail. Workers who leave will get help to find new jobs. The company says it "
        "will keep hiring engineers for the new AI teams. Example Tech said the changes follow a "
        "review of all its products. Older products with few users will be closed. Staff who work "
        "on those products can apply for new roles inside the company. The company also said that "
        "it will pay for training courses in machine learning for workers who stay. Analysts say "
        "that many large firms are making similar changes this year."
    )
    cloud_text = (
        "Students can get 6 months of free cloud credits with a college email. The offer covers "
        "virtual machines, storage and a small database. Students must renew the offer every "
        "month. The provider says the offer is only for students at partner colleges. Credits "
        "cannot be used for crypto mining. The provider will publish the list of partner colleges "
        "on its website. Students who finish a short course can earn extra credits. The provider "
        "says the credits are meant for class projects and learning, not for running a business. "
        "Teachers can ask for a class account that lets them see how much each student has used."
    )
    chip_text = (
        "A university team built a chip that is 3 times faster than older designs. The team used "
        "a new way to move data inside the chip. The chip is still a lab prototype. The team says "
        "it must now test the design with real programs. The work was shared as a research paper. "
        "The team says power use fell by 40%. "
        "The team explained that most time in a normal chip is lost while data moves between the "
        "memory and the processor. Their design keeps the data closer to the processor. "
        "Other researchers said the idea is promising but that results from a lab do not always "
        "carry over to products. The team plans to share its design files so that others can check "
        "the work. A chip maker has not yet said whether it will use the idea."
    )
    return {
        "Companies & Products": [
            d(
                "Companies & Products",
                "Acme launches a free code editor",
                editor_text,
                "Demo News",
                "demo://Acme editor",
                "A laptop showing the AcmeCode editor in a web browser, used in a classroom.",
            ),
            d(
                "Companies & Products",
                "Caf\u00e9 Labs & Co. ships <beta> tool \U0001f680 \u0928\u092e\u0938\u094d\u0924\u0947",
                "This line has an ampersand, angle brackets, an emoji and Hindi text to test the PDF. "
                "It also has a price in rupees: \u20b9499 per month. The tool is in beta and has no picture. "
                "The makers say the beta is free until the end of the test. Users can report problems "
                "inside the tool. The company has not said when the final version will arrive.",
            ),
            d(
                "Companies & Products",
                "GitHub adds a new dashboard for teams",
                "GitHub released a new dashboard. Teams can see all open pull requests in one place. "
                "The dashboard works with iPhone and Android phones. OpenAI models are not used. "
                "Team leaders can filter the list by person or by project. The dashboard is free for "
                "public projects and part of the paid plan for private projects.",
            ),
            d(
                "Companies & Products",
                "Small tool gets a new logo",
                "A small tool changed its logo.",
                "Demo Wire",
            ),
        ],
        "Layoffs & Industry Moves": [
            d(
                "Layoffs & Industry Moves",
                "Example Tech cuts 500 jobs",
                layoff_text,
                "Demo Wire",
                "demo://Example Tech",
                "Office desks at a technology company after a day of meetings.",
            ),
            d(
                "Layoffs & Industry Moves",
                "Small firm pauses hiring",
                "A small firm paused hiring for one quarter.",
                "Demo Wire",
            ),
        ],
        "Jobs & Internships": [
            d(
                "Jobs & Internships",
                "Sample Inc hires summer interns",
                "Sample Inc is hiring 20 software interns. Skills: Python, SQL. Apply by 30 December.",
            ),
            d(
                "Jobs & Internships",
                "Startup opens frontend role",
                "A startup is hiring a frontend developer. Open the link for details.",
            ),
            d(
                "Jobs & Internships",
                "Cloud team needs interns",
                "A cloud team is looking for interns. Open the link for details.",
            ),
        ],
        "Free Tools & Student Offers": [
            d(
                "Free Tools & Student Offers",
                "Cloud provider gives 6 months free to students",
                cloud_text,
                "Demo Cloud Blog",
                "demo://Cloud credits",
                "A student working on a laptop with a cloud dashboard open.",
            ),
        ],
        "New Inventions & Research": [
            d(
                "New Inventions & Research",
                "Researchers build a faster chip",
                chip_text,
                "Demo Science",
                "demo://Faster chip",
                "A close-up of a prototype computer chip on a test board.",
            ),
        ],
        "Trending GitHub Repositories": [
            d(
                "Trending GitHub Repositories",
                "demo-user/awesome-notes",
                "A small tool to organise study notes. Main language: Python. Stars so far: 420.",
                "GitHub",
            ),
            d(
                "Trending GitHub Repositories",
                "demo-user/tiny-compiler",
                "A tiny compiler for learning. Main language: Rust. Stars so far: 380.",
                "GitHub",
            ),
        ],
        "Community Buzz (Social)": [
            d(
                "Community Buzz (Social)",
                "Why is my compiler slow? A long discussion",
                "Hacker News post with 310 points and 120 comments.",
                "Hacker News",
            ),
        ],
    }
