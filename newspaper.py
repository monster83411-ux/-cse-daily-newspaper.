"""newspaper.py - turns finished stories into a broadsheet-style PDF (ReportLab).

The look (modelled on a classic e-paper front page):
  * a big serif masthead and a thin strip of facts on EVERY page, page "n OF N" in the footer;
  * a 4-column justified grid with thin column rules;
  * a black bar for every section with a small italic tagline on the right;
  * each section opens with a HERO story: picture (cropped), caption, kicker, big headline, deck;
  * every story has: kicker, headline, deck (one sentence), byline, text in short paragraphs,
    an optional "WHAT MAY HAPPEN NEXT" box (analysis) and a source line with a link;
  * very short stories are collected in a BYTE-SIZED BRIEFS box, key numbers in a DAY IN NUMBERS panel,
    and page 1 carries an INSIDE THIS EDITION box with real page numbers.
Text flows from column to column (NewsZone), so a story of any length can never break the layout.
"""

import os
from collections import deque
from io import BytesIO
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Frame,
    NextPageTemplate,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus import Image as PdfImage
from reportlab.platypus.flowables import Flowable

import config

W, H = A4
M = 14 * mm  # left / right / top margin
GUT = 4.5 * mm  # space between columns
FULL = W - 2 * M  # width of the whole grid
COL = (FULL - 3 * GUT) / 4  # width of one of the 4 columns
HERO_W = 2 * COL + GUT  # the hero story spans two columns
FOOT = 15 * mm  # space reserved at the bottom for the footer
MAST_FULL, MAST_SMALL = 128, 52  # points used by the full / the small masthead
INK = colors.HexColor("#111111")
BLUE = colors.HexColor("#1a4fa3")  # kickers and source lines
GREY = colors.HexColor("#555555")
RULE = colors.HexColor("#c8c8c8")
PAPER = colors.HexColor("#f2efe7")  # boxes (briefs, numbers, analysis)
FOOTER = "Auto-generated from public sources. AI writes the summaries and analysis - always check the original link."
IMPACT_LABEL = "WHAT MAY HAPPEN NEXT"
IMPACT_NOTE = "Possible next effects - analysis, not reported fact"
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- fonts
FONT_FOLDERS = [os.path.join(HERE, "fonts"), "/usr/share/fonts/truetype/dejavu"]
NEWS_FILES = {  # the newspaper look (needs ALL of them in one folder)
    "CSE-Head": "PlayfairDisplay-VariableFont.ttf",
    "CSE-Text": "NotoSerif-Regular.ttf",
    "CSE-TextI": "NotoSerif-Italic.ttf",
    "CSE-TextB": "NotoSerif-Bold.ttf",
    "CSE-Label": "NotoSans-Bold.ttf",
}
NEWS_FONTS = {
    "head": "CSE-Head",
    "serif": "CSE-Text",
    "serif_i": "CSE-TextI",
    "serif_b": "CSE-TextB",
    "label": "CSE-Label",
}
DEJAVU_FILES = {  # the older look, used if the newspaper fonts are missing
    "CSE-Sans": "DejaVuSans.ttf",
    "CSE-Bold": "DejaVuSans-Bold.ttf",
    "CSE-Italic": "DejaVuSans-Oblique.ttf",
    "CSE-Serif": "DejaVuSerif-Bold.ttf",
}
DEJAVU_FONTS = {
    "head": "CSE-Serif",
    "serif": "CSE-Sans",
    "serif_i": "CSE-Italic",
    "serif_b": "CSE-Bold",
    "label": "CSE-Bold",
}
PLAIN = {
    "head": "Times-Roman",
    "serif": "Times-Roman",
    "serif_i": "Times-Italic",
    "serif_b": "Times-Bold",
    "label": "Helvetica-Bold",
}
FONTS = dict(PLAIN)  # filled in by load_fonts()
GLYPHS = None  # set of characters every font can draw (None = plain mode)


def _try_register(files, names, folder_list):
    for folder in folder_list:
        paths = {n: os.path.join(folder, f) for n, f in files.items()}
        if all(os.path.exists(p) for p in paths.values()):
            try:
                for name, path in paths.items():
                    pdfmetrics.registerFont(TTFont(name, path))
                glyphs = None
                for key in ("head", "serif", "label"):
                    have = set(
                        chr(c) for c in pdfmetrics.getFont(names[key]).face.charToGlyph
                    )
                    glyphs = have if glyphs is None else glyphs & have
                return folder, glyphs
            except Exception:  # noqa: BLE001 - a bad font file must not stop the paper
                continue
    return None, None


def load_fonts():
    """Newspaper fonts (Playfair Display + Noto) -> DejaVu -> plain Times/Helvetica. Returns a text for the log."""
    global FONTS, GLYPHS
    folder, glyphs = _try_register(NEWS_FILES, NEWS_FONTS, FONT_FOLDERS)
    if folder:
        FONTS, GLYPHS = dict(NEWS_FONTS), glyphs
        return "unicode fonts from " + folder + " (newspaper fonts)"
    folder, glyphs = _try_register(DEJAVU_FILES, DEJAVU_FONTS, FONT_FOLDERS)
    if folder:
        FONTS, GLYPHS = dict(DEJAVU_FONTS), glyphs
        return "unicode fonts from " + folder + " (DejaVu safety fonts)"
    FONTS, GLYPHS = dict(PLAIN), None
    return "plain Helvetica (rupee sign and some symbols will be dropped)"


def safe(text):
    """Drop characters the fonts cannot draw (they would print as black boxes), then escape &, <, >."""
    text = (text or "").replace("\u00a0", " ")
    if GLYPHS is None:
        text = text.encode("cp1252", errors="ignore").decode("cp1252")
    else:
        text = "".join(ch for ch in text if ch in GLYPHS or ch == " ")
    return escape("".join(ch for ch in text if ch >= " "))


# ---------------------------------------------------------------- styles
def _hyphenation():
    try:
        import pyphen  # noqa: F401 - ReportLab uses it to break long words at the end of a line
    except ImportError:
        return {}
    return {
        "hyphenationLang": "en_US",
        "embeddedHyphenation": 1,
        "hyphenationMinWordLength": 6,
    }


def styles():
    f, b = FONTS, config.BODY_FONT_PT
    hy = _hyphenation()

    def st(name, **kw):
        base = dict(spaceBefore=0, spaceAfter=0, textColor=INK, alignment=TA_LEFT)
        base.update(kw)
        return ParagraphStyle(name, **base)

    return {
        "note": st(
            "note", fontName=f["serif_i"], fontSize=8, leading=11, textColor=GREY
        ),
        "kicker": st(
            "kicker",
            fontName=f["label"],
            fontSize=5.7,
            leading=7.6,
            textColor=BLUE,
            wordSpace=0.2,
        ),
        "head": st("head", fontName=f["head"], fontSize=15.5, leading=17.2),
        "hero_head": st("hero_head", fontName=f["head"], fontSize=27, leading=29.5),
        "deck": st(
            "deck",
            fontName=f["serif_i"],
            fontSize=b + 0.3,
            leading=b + 3.0,
            textColor=colors.HexColor("#333333"),
        ),
        "hero_deck": st(
            "hero_deck",
            fontName=f["serif_i"],
            fontSize=b + 1.6,
            leading=b + 5.0,
            textColor=colors.HexColor("#333333"),
        ),
        "byline": st(
            "byline", fontName=f["label"], fontSize=4.9, leading=6.4, textColor=GREY
        ),
        "body": st(
            "body",
            fontName=f["serif"],
            fontSize=b,
            leading=b + 2.3,
            alignment=TA_JUSTIFY,
            allowWidows=0,
            allowOrphans=0,
            **hy,
        ),
        "src": st(
            "src", fontName=f["label"], fontSize=5.4, leading=7.4, textColor=BLUE
        ),
        "caption": st(
            "caption", fontName=f["serif_i"], fontSize=5.5, leading=6.9, textColor=GREY
        ),
        "i_title": st(
            "i_title", fontName=f["label"], fontSize=5.6, leading=7.2, textColor=INK
        ),
        "i_note": st(
            "i_note", fontName=f["serif_i"], fontSize=5.2, leading=6.6, textColor=GREY
        ),
        "i_text": st(
            "i_text",
            fontName=f["serif_i"],
            fontSize=b - 0.1,
            leading=b + 2.0,
            alignment=TA_JUSTIFY,
            allowWidows=0,
            allowOrphans=0,
            **hy,
        ),
        "brief_head": st(
            "brief_head", fontName=f["serif_b"], fontSize=b - 0.2, leading=b + 2.0
        ),
        "brief": st(
            "brief",
            fontName=f["serif"],
            fontSize=b - 0.2,
            leading=b + 2.0,
            alignment=TA_JUSTIFY,
            **hy,
        ),
        "box_title": st("box_title", fontName=f["label"], fontSize=7.2, leading=9),
        "num": st("num", fontName=f["head"], fontSize=21, leading=23),
        "num_label": st(
            "num_label", fontName=f["serif"], fontSize=5.6, leading=7.0, textColor=GREY
        ),
    }


def source_line(story):
    """'SOURCE: Name (host) | Read original' - the host is hidden for Google News redirect links."""
    host = urlparse(story["link"]).netloc.replace("www.", "")
    where = f" ({host})" if host and "news.google.com" not in host else ""
    extra = "" if story["ai"] else " | shown without AI summary"
    return (
        f'SOURCE: {safe(story["source"])}{safe(where)} | '
        f'<a href="{escape(story["link"], {chr(34): "&quot;"})}" color="#1a4fa3"><u>Read original</u></a>{extra}'
    )


# ---------------------------------------------------------------- small building blocks
_MEASURE_CANVAS = None


def measure(flowables, width, top=0, bottom=0):
    """Height of a stack of flowables, measured with the SAME table code that draws them."""
    global _MEASURE_CANVAS
    if _MEASURE_CANVAS is None:
        _MEASURE_CANVAS = Canvas(BytesIO())
    items = flowables if isinstance(flowables, list) else [flowables]
    return _cell_table([items], width, top, bottom).wrapOn(
        _MEASURE_CANVAS, width, 100_000
    )[1]


def _cell_table(cells, width, top=0, bottom=0):
    t = Table([cells], colWidths=[width])
    t.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), top),
                ("BOTTOMPADDING", (0, 0), (-1, -1), bottom),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return t


def paragraphs(text, style):
    """A story text may hold several paragraphs (blank line between). One Paragraph each."""
    return [Paragraph(safe(p), style) for p in str(text).split("\n\n") if p.strip()]


class CoverImage(Flowable):
    """A picture cropped to exactly width x height (like a newspaper photo): it fills the box, the edges are cut."""

    def __init__(self, path, width, height, focus=0.35):
        super().__init__()
        self.path, self.width, self.height, self.focus = path, width, height, focus
        self.hAlign = "LEFT"

    def wrap(self, aw, ah):
        return self.width, self.height

    def draw(self):
        iw, ih = ImageReader(self.path).getSize()
        scale = max(self.width / iw, self.height / ih)
        dw, dh = iw * scale, ih * scale
        x = (self.width - dw) / 2
        y = (
            self.height + (dh - self.height) * self.focus - dh
        )  # keep more of the top (faces, headlines)
        c = self.canv
        c.saveState()
        p = c.beginPath()
        p.rect(0, 0, self.width, self.height)
        c.clipPath(p, stroke=0, fill=0)
        c.drawImage(self.path, x, y, dw, dh)
        c.restoreState()


def picture_size(story):
    """(width, height) in pixels of the story's picture file, or None if there is no readable picture."""
    path = story.get("image_path")
    if not path or not os.path.exists(path):
        return None
    try:
        return ImageReader(path).getSize()
    except Exception:  # noqa: BLE001 - an unreadable file means: no picture
        return None


def photo(story, S, width, height):
    """[picture, caption] for a story, or []."""
    size = picture_size(story)
    if size is None:
        return []
    path = story["image_path"]
    iw, ih = size
    if story.get("image_kind") == "logo":
        scale = min(width * 0.5 / iw, 22 * mm / ih)
        img = PdfImage(path, width=iw * scale, height=ih * scale)
        img.hAlign = "LEFT"
    else:
        img = CoverImage(path, width, height)
    credit = story.get("image_credit") or ""
    alt = (story.get("image_alt") or "").strip()
    caption = (alt + " " if alt else "") + (f"Photo: {credit}" if credit else "")
    return (
        [img, Paragraph(safe(caption.strip()), S["caption"])]
        if caption.strip()
        else [img]
    )


def impact_box(story, S, width):
    """The clearly labelled analysis block (requirement R4 / A1 / A8)."""
    cell = [
        Paragraph(IMPACT_LABEL, S["i_title"]),
        Paragraph(IMPACT_NOTE, S["i_note"]),
        Spacer(1, 2),
        Paragraph(safe(story["impact"]), S["i_text"]),
    ]
    box = Table([[cell]], colWidths=[width])
    box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), PAPER),
                ("LINEBEFORE", (0, 0), (0, -1), 2, INK),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return box


def byline(story):
    who = safe(story["source"]).upper()
    return (
        f"AI SUMMARY \u2022 REPORTED BY {who}"
        if story["ai"]
        else f"ORIGINAL TEXT \u2022 FROM {who}"
    )


def kicker(story, section, lead=False):
    parts = [section.upper()]
    if lead:
        parts.append("LEAD STORY")
    elif story.get("entity"):
        parts.append(story["entity"].upper())
    return safe(" \u2022 ".join(parts))


class Atom:
    """One piece of a story that flows through the columns. keep=True means: stay together with the next piece."""

    def __init__(self, flowable, keep=False, split_ok=True):
        self.f, self.keep, self.split_ok = flowable, keep, split_ok


def header_flowables(story, section, S, hero, lead_label=False, with_photo=True):
    """Photo, caption, kicker, headline, deck, byline of a story (as plain flowables, no spacing tricks)."""
    out = []
    if with_photo:
        out += photo(story, S, HERO_W if hero else COL, 126 if hero else 74)
        if out:
            out.append(Spacer(1, 3))
    out.append(Paragraph(kicker(story, section, lead_label), S["kicker"]))
    out.append(Spacer(1, 1.5))
    out.append(Paragraph(safe(story["headline"]), S["hero_head" if hero else "head"]))
    if story.get("deck"):
        out.append(Spacer(1, 2.5))
        out.append(Paragraph(safe(story["deck"]), S["hero_deck" if hero else "deck"]))
    out.append(Spacer(1, 2.5))
    out.append(Paragraph(byline(story), S["byline"]))
    out.append(Spacer(1, 3))
    return out


def body_atoms(story, S):
    """The text of a story: paragraphs (they may split between columns), analysis box, source line."""
    atoms = []
    for p in paragraphs(story["body"], S["body"]):
        atoms.append(Atom(p))
        atoms.append(Atom(Spacer(1, 2.5), keep=False))
    if story.get("impact"):
        atoms.append(Atom(Spacer(1, 1.5)))
        atoms.append(Atom(impact_box(story, S, COL)))
        atoms.append(Atom(Spacer(1, 4)))
    atoms.append(Atom(Paragraph(source_line(story), S["src"])))
    atoms.append(Atom(Spacer(1, 11)))
    return atoms


SHORT_STORY_PT = (
    260  # a story shorter than this (in points) is never split between two columns
)


def story_atoms(story, section, S):
    atoms = [
        Atom(f, keep=True) for f in header_flowables(story, section, S, hero=False)
    ]
    atoms += body_atoms(story, S)
    if (
        sum(_height(a.f) for a in atoms) <= SHORT_STORY_PT
    ):  # keep a short story in one piece
        for a in atoms[:-2]:
            a.keep, a.split_ok = True, False
    return atoms


# ---------------------------------------------------------------- the column flow engine
def _height(flowable):
    return measure(flowable, COL)


def fill(atoms, heights, limits=None):
    """Pour atoms into columns of the given heights (limits = the tallest each column could ever be).
    Paragraphs split between columns (never leaving a lone line); headline pieces marked keep stay
    with what follows. Returns (columns, leftover_atoms).
    """
    limits = limits or heights
    cols = [[] for _ in heights]
    used = [0.0] * len(heights)
    queue = deque(atoms)
    ci = 0
    while queue and ci < len(heights):
        a = queue.popleft()
        h = _height(a.f)
        room = heights[ci] - used[ci]
        if h <= room + 0.01:
            cols[ci].append(a)
            used[ci] += h
            continue
        if isinstance(a.f, Paragraph) and a.split_ok and room > 12:
            parts = a.f.split(COL, room)
            if len(parts) == 2:
                cols[ci].append(Atom(parts[0]))
                used[ci] += _height(parts[0])
                queue.appendleft(Atom(parts[1], a.keep, a.split_ok))
                ci += 1
                continue
        back = []
        while cols[ci] and cols[ci][-1].keep:
            back.append(cols[ci].pop())
        chain_h = sum(_height(x.f) for x in back)
        if (
            back and chain_h + h > limits[ci] + 0.01
        ):  # the whole story can never fit in one column: let it split
            cols[ci] = cols[ci] + list(reversed(back))
            back = []
        used[ci] = sum(_height(x.f) for x in cols[ci])
        queue.appendleft(a)
        for b in back:
            queue.appendleft(b)
        ci += 1
    return cols, list(queue)


class NewsZone(Flowable):
    """Stories poured into 4 balanced columns; an optional hero block spans the first two columns on top.
    If everything does not fit on the page the rest continues on the next page."""

    def __init__(self, atoms, hero=None):
        super().__init__()
        self.atoms, self.hero = atoms, hero
        self.hero_h = measure(hero, HERO_W) if hero else 0
        self._drawn = None

    def heights(self, total):
        if self.hero:
            return [total - self.hero_h, total - self.hero_h, total, total]
        return [total] * 4

    def _layout(self, avail):
        """Smallest zone height <= avail that holds everything (or avail itself, with leftovers)."""
        limits = self.heights(avail)
        cols, left = fill(self.atoms, limits, limits)
        if left:
            return avail, cols, left
        lo, hi, best = self.hero_h + 10, avail, cols
        for _ in range(16):
            mid = (lo + hi) / 2
            c2, l2 = fill(self.atoms, self.heights(mid), limits)
            if l2:
                lo = mid
            else:
                hi, best = mid, c2
        return hi, best, []

    def _table(self, cols, with_hero):
        g = GUT / 2
        cells = [[a.f for a in col] or "" for col in cols]
        if with_hero and self.hero:
            rows = [
                [self.hero, "", "", "", "", "", cells[2], "", "", cells[3]],
                [cells[0], "", "", cells[1], "", "", "", "", "", ""],
            ]
            style = [
                ("SPAN", (0, 0), (3, 0)),
                ("SPAN", (6, 0), (6, 1)),
                ("SPAN", (9, 0), (9, 1)),
                ("LINEAFTER", (4, 0), (4, 1), 0.4, RULE),
                ("LINEAFTER", (7, 0), (7, 1), 0.4, RULE),
            ]
            if (
                cells[0] != "" and cells[1] != ""
            ):  # a rule between the two columns under the hero only if both have text
                style.append(("LINEAFTER", (1, 1), (1, 1), 0.4, RULE))
        else:
            rows = [[cells[0], "", "", cells[1], "", "", cells[2], "", "", cells[3]]]
            style = [("LINEAFTER", (i, 0), (i, 0), 0.4, RULE) for i in (1, 4, 7)]
        t = Table(rows, colWidths=[COL, g, g, COL, g, g, COL, g, g, COL])
        t.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]
                + style
            )
        )
        return t

    def wrap(self, aw, ah):
        total, cols, left = self._layout(ah - 1)
        if left:
            self._drawn = None
            self.width, self.height = (
                aw,
                ah + 1_000_000,
            )  # too tall: ReportLab will call split()
            return self.width, self.height
        self._drawn = self._table(cols, True)
        self.width, self.height = self._drawn.wrap(aw, ah)
        return self.width, self.height

    def draw(self):
        self._drawn.drawOn(self.canv, 0, 0)

    def split(self, aw, ah):
        if ah < self.hero_h + 60:
            return []
        total, cols, left = self._layout(ah - 1)
        if not any(cols) and not self.hero:
            return []
        first = self._table(cols, True)
        return [first] + ([NewsZone(left)] if left else [])


class SectionBar(Flowable):
    """The black section bar with an italic tagline on the right."""

    def __init__(self, name, tagline):
        super().__init__()
        self.name, self.tagline = name, tagline

    def wrap(self, aw, ah):
        self.width = aw
        return aw, 18 + 7

    def draw(self):
        c = self.canv
        c.setFillColor(INK)
        c.rect(0, 7, self.width, 18 - 0, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont(FONTS["label"], 9)
        c.drawString(8, 7 + 5.6, safe(self.name.upper()).replace("&amp;", "&"))
        if self.tagline:
            c.setFont(FONTS["serif_i"], 7)
            c.drawRightString(
                self.width - 8, 7 + 5.8, safe(self.tagline).replace("&amp;", "&")
            )


# ---------------------------------------------------------------- briefs, numbers, page furniture
def is_brief(story):
    return (
        (not picture_size(story))
        and (not story.get("impact"))
        and len(story["body"]) <= config.BRIEF_MAX_CHARS
    )


def briefs_box(briefs, S):
    """BYTE-SIZED BRIEFS: very short stories, three columns, in a tinted box."""
    cells = []
    for section, s in briefs:
        text = (
            f'{safe(s["headline"])}.'
            if not s["headline"].endswith((".", "?", "!"))
            else safe(s["headline"])
        )
        cells.append(
            [
                Paragraph(safe(section.upper()), S["kicker"]),
                Paragraph(
                    f'<font name="{FONTS["serif_b"]}">{text}</font> {safe(s["body"]).replace(chr(10), " ")}',
                    S["brief"],
                ),
                Spacer(1, 2),
                Paragraph(source_line(s), S["src"]),
            ]
        )
    rows = [[Paragraph("BYTE-SIZED BRIEFS", S["box_title"]), "", ""]]
    for i in range(0, len(cells), 3):
        row = cells[i : i + 3]
        rows.append(row + [""] * (3 - len(row)))
    t = Table(rows, colWidths=[FULL / 3] * 3, repeatRows=1, splitByRow=1)
    t.setStyle(
        TableStyle(
            [
                ("SPAN", (0, 0), (-1, 0)),
                ("BACKGROUND", (0, 0), (-1, -1), PAPER),
                ("BOX", (0, 0), (-1, -1), 0.8, INK),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LINEAFTER", (0, 1), (1, -1), 0.4, RULE),
            ]
        )
    )
    return t


def key_numbers(stories_by_section):
    """Up to 8 verified key figures, taken round-robin so every section can appear."""
    pools = [[s for s in v if s.get("figure")] for v in stories_by_section.values()]
    picked = []
    while len(picked) < 8 and any(pools):
        for pool in pools:
            if pool and len(picked) < 8:
                picked.append(pool.pop(0))
    return picked


def numbers_box(picked, S):
    cells = [
        [
            Paragraph(safe(s["figure"]), S["num"]),
            Paragraph(safe(s["figure_label"]), S["num_label"]),
        ]
        for s in picked
    ]
    while len(cells) % 4:
        cells.append("")
    rows = [[Paragraph("THE DAY IN NUMBERS", S["box_title"]), "", "", ""]] + [
        cells[i : i + 4] for i in range(0, len(cells), 4)
    ]
    t = Table(rows, colWidths=[FULL / 4] * 4)
    t.setStyle(
        TableStyle(
            [
                ("SPAN", (0, 0), (-1, 0)),
                ("BOX", (0, 0), (-1, -1), 0.8, INK),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("LINEAFTER", (0, 1), (-2, -1), 0.4, RULE),
            ]
        )
    )
    return t


def inside_lines(stories_by_section, section_pages, max_chars):
    """Lines of the INSIDE THIS EDITION box: page number, section, top headlines (cut to fit one line)."""
    lines = []
    for section, stories in stories_by_section.items():
        if not stories:
            continue
        page = section_pages.get(section, "?")
        text = " \u00b7 ".join(s["headline"] for s in stories[:2])
        lines.append((f"PAGE {page}", section.upper(), text))
    return lines


def _fit(text, font, size, width):
    """The text cut so that it (plus '...') fits in the given width."""
    text = safe(text).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + "...", font, size) > width:
        text = text[:-1].rstrip()
    return text + "..."


class EditionDoc(BaseDocTemplate):
    def __init__(self, path, edition_date, info, counts):
        super().__init__(
            path,
            pagesize=A4,
            leftMargin=M,
            rightMargin=M,
            topMargin=M,
            bottomMargin=FOOT,
            title=f"CSE Daily - {edition_date}",
            author="CSE Daily Bot",
        )
        self.edition_date, self.info, self.counts = edition_date, info, counts
        self.section_pages = {}
        self.inside = inside_lines(info["stories"], info["sections"], 100)
        self.box_h = 15 + 9.2 * len(self.inside) + 5 if self.inside else 0
        kw = dict(leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        bottom = FOOT + 4
        self.addPageTemplates(
            [
                PageTemplate(
                    id="first",
                    frames=[
                        Frame(
                            M,
                            bottom + (self.box_h + 8 if self.box_h else 0),
                            FULL,
                            H
                            - M
                            - MAST_FULL
                            - bottom
                            - (self.box_h + 8 if self.box_h else 0),
                            id="p1",
                            **kw,
                        )
                    ],
                    onPage=self.draw_first,
                ),
                PageTemplate(
                    id="later",
                    frames=[
                        Frame(
                            M,
                            bottom,
                            FULL,
                            H
                            - M
                            - (
                                MAST_FULL
                                if config.FULL_MASTHEAD_EVERY_PAGE
                                else MAST_SMALL
                            )
                            - bottom,
                            id="pn",
                            **kw,
                        )
                    ],
                    onPage=self.draw_later,
                ),
            ]
        )

    def afterFlowable(self, f):
        if isinstance(f, SectionBar):
            self.section_pages.setdefault(f.name, self.page)

    # ---- page furniture
    def masthead(self, c, full):
        label, serif_i, head = FONTS["label"], FONTS["serif_i"], FONTS["head"]
        top = H - M
        c.setFillColor(INK)
        c.setFont(label, 5.3)
        c.drawCentredString(
            W / 2, top - 6, "e-Paper | Free | Built every morning from public sources"
        )
        c.setStrokeColor(INK)
        c.setLineWidth(0.4)
        c.line(M, top - 11, W - M, top - 11)
        if full:
            c.setFont(head, 54)
            c.drawCentredString(W / 2, top - 62, "CSE Daily")
            c.setFont(serif_i, 8.6)
            c.drawCentredString(
                W / 2,
                top - 86,
                "Engineering & Computer Science News \u2014 Morning Edition",
            )
            y = top - 93
        else:
            c.setFont(head, 20)
            c.drawString(M, top - 31, "CSE Daily")
            c.setFont(label, 6.3)
            c.drawRightString(W - M, top - 30, safe(self.edition_date).upper())
            y = top - 38
        c.setLineWidth(1.6)
        c.line(M, y, W - M, y)
        c.setLineWidth(0.5)
        c.line(M, y - 3, W - M, y - 3)
        if full:
            sy = y - 14
            c.setFont(label, 6.1)
            c.drawString(M, sy, safe(self.edition_date))
            c.drawCentredString(W / 2, sy, "MORNING EDITION")
            n_s, n_p = self.counts["stories"], self.counts["photos"]
            right = f"{n_s} {'STORY' if n_s == 1 else 'STORIES'} | {n_p} {'PHOTO' if n_p == 1 else 'PHOTOS'} | FREE"
            c.drawRightString(W - M, sy, right)
            c.setLineWidth(0.8)
            c.line(M, sy - 5, W - M, sy - 5)

    def footer(self, c):
        c.setStrokeColor(INK)
        c.setLineWidth(0.6)
        c.line(M, FOOT, W - M, FOOT)
        c.setFont(FONTS["label"], 5.3)
        c.setFillColor(INK)
        c.drawString(M, FOOT - 9, FOOTER)
        total = self.info.get("total") or "?"
        c.drawRightString(W - M, FOOT - 9, f"PAGE {self.page} OF {total}")

    def draw_first(self, c, doc):
        self.masthead(c, True)
        self.footer(c)
        if self.inside:
            top = FOOT + 4 + self.box_h
            c.setFillColor(colors.white)
            c.setStrokeColor(INK)
            c.setLineWidth(0.9)
            c.rect(M, FOOT + 4, FULL, self.box_h, fill=1, stroke=1)
            c.setFillColor(INK)
            c.setFont(FONTS["label"], 6.2)
            c.drawString(M + 6, top - 10, "INSIDE THIS EDITION")
            y = top - 20
            for page, section, text in self.inside:
                c.setFillColor(BLUE)
                c.setFont(FONTS["label"], 5.4)
                c.drawString(M + 6, y, page)
                c.setFillColor(INK)
                c.drawString(M + 38, y, safe(section).replace("&amp;", "&"))
                x = (
                    M
                    + 38
                    + stringWidth(
                        safe(section).replace("&amp;", "&"), FONTS["label"], 5.4
                    )
                    + 8
                )
                c.setFont(FONTS["serif"], 6.3)
                c.drawString(x, y, _fit(text, FONTS["serif"], 6.3, W - M - 6 - x))
                y -= 9.2

    def draw_later(self, c, doc):
        self.masthead(c, config.FULL_MASTHEAD_EVERY_PAGE)
        self.footer(c)


# ---------------------------------------------------------------- the whole paper
def split_briefs(stories_by_section):
    """(stories for the sections, briefs). A section made only of very short stories keeps them in place."""
    main, briefs = {}, []
    for section, stories in stories_by_section.items():
        keep = [s for s in stories if not is_brief(s)]
        if keep:
            main[section] = keep
            briefs += [(section, s) for s in stories if is_brief(s)]
        else:
            main[section] = list(stories)
    return main, briefs


def choose_hero(stories):
    """The best story of a section: picture first, then analysis, then the longest text. Returns an index or None."""
    if not stories:
        return None
    return max(
        range(len(stories)),
        key=lambda i: (
            bool(stories[i].get("image_path")),
            bool(stories[i].get("impact")),
            len(stories[i]["body"]),
            -i,
        ),
    )


def is_hero_worthy(story):
    """A story gets the big hero treatment only if it has a picture, an analysis box or real length."""
    return bool(
        story.get("image_path") or story.get("impact") or len(story["body"]) >= 700
    )


def split_leads(stories, how_many):
    """Kept for compatibility: (leads, others) with the lead chosen by choose_hero()."""
    if how_many <= 0 or not stories:
        return [], list(stories)
    i = choose_hero(stories)
    return [stories[i]], [s for k, s in enumerate(stories) if k != i]


def build_flow(S, stories_by_section, notes, briefs, picked_numbers):
    flow = [NextPageTemplate("later")] + [Paragraph(safe(n), S["note"]) for n in notes]
    first_section = True
    for section, stories in stories_by_section.items():
        bar = SectionBar(section, config.SECTION_TAGLINES.get(section, ""))
        if not stories:
            flow += [
                CondPageBreak(60),
                bar,
                Paragraph("No new stories in this section today.", S["note"]),
            ]
            first_section = False
            continue
        hero_story, rest, hero = None, list(stories), None
        k = choose_hero(stories)
        if config.LEAD_PER_SECTION.get(section, 1) >= 1 and is_hero_worthy(stories[k]):
            hero_story = stories[k]
            rest = [s for i, s in enumerate(stories) if i != k]
            hero = header_flowables(
                hero_story, section, S, hero=True, lead_label=first_section
            )
        atoms = body_atoms(hero_story, S) if hero_story else []
        for s in rest:
            atoms += story_atoms(s, section, S)
        zone = NewsZone(atoms, hero)
        flow += [
            CondPageBreak(zone.hero_h + 70 if hero else 110),
            bar,
            zone,
            Spacer(1, 4),
        ]
        first_section = False
    if picked_numbers and config.KEY_NUMBERS_ENABLED and len(picked_numbers) >= 3:
        flow += [
            CondPageBreak(110),
            Spacer(1, 4),
            numbers_box(picked_numbers, S),
            Spacer(1, 8),
        ]
    if briefs:
        flow += [CondPageBreak(110), briefs_box(briefs, S)]
    flow.append(Spacer(1, 1))
    return flow


def build_pdf(path, stories_by_section, edition_date, notes=()):
    mode = load_fonts()
    print("  fonts:", mode)
    S = styles()
    total = sum(len(v) for v in stories_by_section.values())
    photos = sum(1 for v in stories_by_section.values() for s in v if picture_size(s))
    counts = {"stories": total, "photos": photos}
    main, briefs = split_briefs(stories_by_section)
    numbers = key_numbers(main) if config.KEY_NUMBERS_ENABLED else []
    info = {"total": 0, "sections": {}, "stories": main}
    for _ in range(
        2
    ):  # pass 1 learns the page numbers, pass 2 prints them ("INSIDE THIS EDITION", "PAGE n OF N")
        doc = EditionDoc(path, edition_date, info, counts)
        doc.build(build_flow(S, main, notes, briefs, list(numbers)))
        info = {"total": doc.page, "sections": dict(doc.section_pages), "stories": main}
    return path
