"""images.py - finds and prepares ONE relevant picture for important stories (requirement R3).

Plan (every step can fail, and a failure NEVER stops the newspaper - the story simply has no picture):
  1. sources.py reads the article page and notes its Open Graph / Twitter picture address.
  2. attach_images() downloads those pictures (several at once, 5 second limit each),
     rejects logos, icons, flat placeholders and pictures used by many stories.
  3. If an important story has no picture but names a company, we try Wikipedia's page
     picture for that company (only if the page really is about a company or product).
  4. Every picture is resized and saved as a small JPEG for the PDF.
"""

import hashlib
import io
import json
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlparse

import config
import web

try:
    from PIL import Image, ImageStat

    Image.MAX_IMAGE_PIXELS = 30_000_000  # a "decompression bomb" picture raises an error instead of eating memory
except ImportError:  # Pillow missing: no pictures, but the paper still builds
    Image = ImageStat = None

ALT_KEYS = (
    "og:image:alt",
    "twitter:image:alt",
)  # the page's own description of its picture (the caption)
IMAGE_KEYS = (  # the places a page announces its main picture, best first
    "og:image:secure_url",
    "og:image:url",
    "og:image",
    "twitter:image",
    "twitter:image:src",
)
# Addresses of site-wide banners, logos and tracking pixels: decorative noise, never wanted.
DECORATIVE = re.compile(
    r"logo|favicon|sprite|placeholder|default[-_]?(?:image|og|share|social|thumb)|"
    r"social[-_]?preview|githubassets|avatar|gravatar|tracking|spacer|1x1|"
    r"(?:^|[/_-])blank(?:[._-]|$)|\.svg(?:$|\?)|\.gif(?:$|\?)|\.ico(?:$|\?)",
    re.I,
)
COMPANY_WORDS = re.compile(
    r"compan|corporat|multinational|manufactur|developer|software|semiconductor|technology|"
    r"platform|service|network|search engine|operating system|programming language|"
    r"cloud|startup|e-commerce|social media|artificial intelligence|chip|brand|"
    r"online|web|app\b|application|framework|library|database|browser|processor",
    re.I,
)


# ---------------------------------------------------------------- finding the picture address
class _MetaReader(HTMLParser):
    """Collects <meta property="og:image" content="..."> style tags and <link rel="image_src">."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = {}
        self.alt = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").strip().lower()
            if key in IMAGE_KEYS and a.get("content", "").strip():
                self.found.setdefault(key, []).append(a["content"].strip())
            elif key in ALT_KEYS and a.get("content", "").strip():
                self.alt.append(a["content"].strip())
        elif tag == "link" and "image_src" in a.get("rel", "").lower().split():
            if a.get("href", "").strip():
                self.found.setdefault("image_src", []).append(a["href"].strip())


def is_decorative(url):
    return bool(DECORATIVE.search(url or ""))


def image_url_from_html(page_html, base_url):
    """The article's own picture address (absolute), or None. Skips logos and banners."""
    end = re.search(r"</head\s*>", page_html, flags=re.I)
    head = page_html[: end.end()] if end else page_html[:200_000]
    reader = _MetaReader()
    try:
        reader.feed(head)
    except Exception:  # noqa: BLE001 - broken HTML must never stop the paper
        pass
    for key in IMAGE_KEYS + ("image_src",):
        for raw in reader.found.get(key, []):
            url = urljoin(base_url, raw)
            if url.startswith(("http://", "https://")) and not is_decorative(url):
                return url
    return None


def clean_alt(text):
    """A usable picture caption from the page's description of the picture, or "".
    (File names and one-word labels are not captions.)"""
    text = " ".join((text or "").split())
    if (
        len(text) < 15
        or " " not in text
        or re.search(r"\.(jpe?g|png|webp|gif)$", text, re.I)
    ):
        return ""
    if len(text) > 170:
        text = text[:170].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    return text


def image_alt_from_html(page_html):
    """The page's own caption for its picture (og:image:alt / twitter:image:alt), or ""."""
    end = re.search(r"</head\s*>", page_html, flags=re.I)
    head = page_html[: end.end()] if end else page_html[:200_000]
    reader = _MetaReader()
    try:
        reader.feed(head)
    except Exception:  # noqa: BLE001 - broken HTML must never stop the paper
        return ""
    for raw in reader.alt:
        alt = clean_alt(raw)
        if alt:
            return alt
    return ""


# ---------------------------------------------------------------- making the picture ready
def prepare_image(data, min_size=None, max_aspect=3.5):
    """Check and shrink a picture. Returns (jpeg_bytes, width, height). Raises ValueError if unusable."""
    if Image is None:
        raise ValueError("Pillow is not installed")
    min_w, min_h = min_size or (config.IMAGE_MIN_WIDTH, config.IMAGE_MIN_HEIGHT)
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ("JPEG", "PNG", "WEBP"):
            raise ValueError("unsupported picture type: " + str(img.format))
        img.load()
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001 - corrupt, truncated, or too large
        raise ValueError("cannot read picture: " + type(e).__name__) from e
    w, h = img.size
    if w < min_w or h < min_h:
        raise ValueError(f"picture is too small ({w}x{h})")
    if not 0.5 <= w / h <= max_aspect:
        raise ValueError("picture has an odd shape")
    if img.mode in ("RGBA", "LA", "P"):  # transparent areas become white, not black
        img = img.convert("RGBA")
        flat = Image.new("RGB", img.size, "white")
        flat.paste(img, mask=img.split()[-1])
        img = flat
    else:
        img = img.convert("RGB")
    if ImageStat.Stat(img.convert("L")).stddev[0] < 6:
        raise ValueError("picture is one flat colour")
    if w > config.IMAGE_MAX_WIDTH:
        img = img.resize(
            (config.IMAGE_MAX_WIDTH, round(h * config.IMAGE_MAX_WIDTH / w)),
            Image.Resampling.LANCZOS,
        )
    out = io.BytesIO()
    img.save(out, "JPEG", quality=80, optimize=True)
    return out.getvalue(), img.size[0], img.size[1]


def make_demo_image(path, label):
    """Demo mode only: a plain generated picture so the layout can be tested without internet."""
    from PIL import ImageDraw

    img = Image.new("RGB", (640, 360), (30, 58, 138))
    draw = ImageDraw.Draw(img)
    for i in range(0, 360, 24):  # diagonal stripes so the picture is not flat
        draw.line([(0, i), (i * 1.8, 0)], fill=(59, 130, 246), width=6)
    draw.rectangle([40, 130, 600, 230], fill=(255, 255, 255))
    draw.text((60, 170), "DEMO PICTURE - " + label[:40], fill=(17, 24, 39))
    img.save(path, "JPEG", quality=80)
    return path


def fetch_story_image(
    page_url=None, image_url=None, folder="output/images", min_size=None, max_aspect=3.5
):
    """Return the local path of one prepared picture, or None.
    Give image_url if you already know it, or page_url to look for the article's own picture.
    """
    try:
        os.makedirs(folder, exist_ok=True)
        if image_url and image_url.startswith("demo://"):
            return make_demo_image(
                os.path.join(
                    folder, hashlib.sha1(image_url.encode()).hexdigest()[:12] + ".jpg"
                ),
                image_url[7:],
            )
        if not image_url and page_url:
            page = web.safe_get(
                page_url,
                timeout=config.IMAGE_TIMEOUT + 3,
                max_bytes=config.PAGE_MAX_BYTES,
            )
            image_url = image_url_from_html(page.text, page.url)
        if not image_url or is_decorative(image_url):
            return None
        shot = web.safe_get(
            image_url,
            timeout=config.IMAGE_TIMEOUT,
            max_bytes=config.IMAGE_MAX_BYTES,
            must_fit=True,
            total_seconds=config.IMAGE_TIMEOUT + 3,
            headers={"Accept": "image/jpeg,image/png,image/webp,*/*;q=0.5"},
        )
        if shot.content_type and not shot.content_type.startswith("image/"):
            return None
        jpeg, _w, _h = prepare_image(shot.content, min_size, max_aspect)
        path = os.path.join(
            folder, hashlib.sha1(image_url.encode()).hexdigest()[:12] + ".jpg"
        )
        with open(path, "wb") as f:
            f.write(jpeg)
        return path
    except (
        Exception
    ) as e:  # noqa: BLE001 - any picture problem = no picture, paper goes on
        print(f"    no picture ({type(e).__name__}: {str(e)[:60]})")
        return None


# ---------------------------------------------------------------- Wikipedia fallback for companies
def wikipedia_picture(entity, source_text):
    """(picture_address, kind) for a company/product from its Wikipedia page, or (None, None).
    Strict: the name must appear in the story's source, the page must be a normal page (not a
    disambiguation list) and must describe a company, product or technology."""
    entity = (entity or "").strip()
    if not entity or entity.lower() not in source_text.lower():
        return None, None
    try:
        api = "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(
            entity.replace(" ", "_"), safe=""
        )
        page = web.safe_get(
            api,
            timeout=config.IMAGE_TIMEOUT,
            max_bytes=200_000,
            headers={"Accept": "application/json"},
        )
        data = json.loads(page.text)
    except Exception:  # noqa: BLE001
        return None, None
    if data.get("type") != "standard":
        return None, None
    about = (data.get("description") or "") + " " + (data.get("extract") or "")[:300]
    if not COMPANY_WORDS.search(about):
        return None, None
    thumb = data.get("thumbnail") or {}
    if isinstance(thumb, dict) and str(thumb.get("source", "")).startswith("https://"):
        return thumb["source"], "logo"
    return None, None


# ---------------------------------------------------------------- the whole picture step
def _host(url):
    return urlparse(url).netloc.replace("www.", "")


def attach_images(stories_by_section, folder="output/images"):
    """Add image_path / image_credit / image_kind to the stories that get a picture.
    Never raises. Returns how many pictures were attached."""
    if not config.ENABLE_IMAGES or Image is None:
        return 0
    try:
        os.makedirs(folder, exist_ok=True)
        owner, candidates = {}, []
        counts = Counter(
            s["image_url"]
            for v in stories_by_section.values()
            for s in v
            if s.get("image_url")
        )
        for section, stories in stories_by_section.items():
            tries = 0
            for s in stories:
                owner[id(s)] = section
                url = s.get("image_url")
                # a picture used by several stories is a site banner, not news: skip it
                if (
                    url
                    and counts[url] == 1
                    and not is_decorative(url)
                    and tries < config.IMAGES_PER_SECTION + 1
                ):
                    candidates.append(s)
                    tries += 1
        candidates = candidates[: config.MAX_IMAGES_PER_PAPER * 2]
        with ThreadPoolExecutor(max_workers=config.FETCH_WORKERS) as pool:
            paths = list(
                pool.map(
                    lambda s: fetch_story_image(
                        image_url=s["image_url"], folder=folder
                    ),
                    candidates,
                )
            )
        used, got = Counter(), 0
        for s, path in zip(candidates, paths):
            section = owner[id(s)]
            if (
                not path
                or got >= config.MAX_IMAGES_PER_PAPER
                or used[section] >= config.IMAGES_PER_SECTION
            ):
                continue
            s["image_path"], s["image_kind"] = path, "photo"
            s["image_credit"] = (
                "demo"
                if s["image_url"].startswith("demo://")
                else _host(s["image_url"])
            )
            used[section] += 1
            got += 1
        got += _logo_pass(stories_by_section, used, got, folder)
        return got
    except Exception as e:  # noqa: BLE001 - the picture step must never stop the paper
        print(
            f"  picture step failed ({type(e).__name__}: {e}); paper goes on without pictures"
        )
        return 0


def _logo_pass(stories_by_section, used, got, folder):
    """Wikipedia picture for important stories that still have none and name a company."""
    if not config.ENABLE_LOGO_FALLBACK:
        return 0
    added = 0
    for section, stories in stories_by_section.items():
        for s in stories[:3]:
            if added >= config.LOGO_MAX or got + added >= config.MAX_IMAGES_PER_PAPER:
                return added
            if used[section] >= config.IMAGES_PER_SECTION:
                break
            if (
                s.get("image_path")
                or not s.get("entity")
                or s.get("image_url", "").startswith("demo://")
            ):
                continue
            url, kind = wikipedia_picture(
                s["entity"], s["headline"] + " " + s["body"] + " " + s["title_key"]
            )
            if not url:
                continue
            path = fetch_story_image(
                image_url=url, folder=folder, min_size=(120, 60), max_aspect=6.0
            )
            if path:
                s["image_path"], s["image_kind"], s["image_credit"] = (
                    path,
                    kind,
                    "Wikipedia",
                )
                used[section] += 1
                added += 1
    return added
