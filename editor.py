"""editor.py - asks the AI to write stories, then CHECKS the AI's work.

The checks (the AI is never trusted blindly):
  1. numbers   - every number in the AI text must exist in the source text
  2. words     - spelled-out numbers (three, million...) and months/weekdays must exist in the source
  3. capitals  - names such as GitHub, iPhone, OpenAI keep the capital letters the source used
  4. sentences - a sentence that breaks a rule is removed; the rest of the story is kept
  5. fallback  - if nothing usable is left, the original words are shown (no AI label)
"""

import json
import re
from difflib import SequenceMatcher

import config
import llm
import prompts


# ---------------------------------------------------------------- reading the AI's reply
def _salvage(text):
    """A broken or cut-off reply: pick out every complete {...} story object we can still read."""
    decoder, objects, i = json.JSONDecoder(), [], text.find("[")
    while 0 <= i < len(text):
        j = text.find("{", i)
        if j == -1:
            break
        try:
            obj, i = decoder.raw_decode(text, j)
        except json.JSONDecodeError:
            break
        objects.append(obj)
    return objects


def _text_field(story, key, limit):
    value = story.get(key)
    value = "" if value is None else str(value).strip()
    return "" if value.lower() in ("null", "none", "n/a", "-") else value[:limit]


def parse_reply(reply, n_items):
    """Return (stories, damaged). Raises ValueError if nothing usable is in the reply.
    damaged=True means the reply was cut off or broken and we saved what we could."""
    text = re.sub(r"```(?:json)?", "", reply).strip()
    starts = [p for p in (text.find("{"), text.find("[")) if p != -1]
    if not starts:
        raise ValueError("no JSON found")
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    damaged = False
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        data, damaged = _salvage(text[start:]), True
    if isinstance(data, dict):
        data = data.get("stories")
    if not isinstance(data, list):
        raise ValueError("no stories list")
    good, used = [], set()
    for s in data:
        if not isinstance(s, dict):
            continue
        try:
            i = int(s["id"])
        except (KeyError, TypeError, ValueError):
            continue
        head, body = _text_field(s, "headline", 200), _text_field(s, "body", 6000)
        if 1 <= i <= n_items and i not in used and head and body:
            used.add(i)
            good.append(
                {
                    "id": i,
                    "headline": head,
                    "body": body,
                    "impact": _text_field(s, "impact", 1500),
                    "entity": _text_field(s, "entity", 60),
                    "deck": _text_field(s, "deck", 400),
                    "figure": _text_field(s, "figure", 40),
                    "figure_label": _text_field(s, "figure_label", 200),
                }
            )
    if damaged and not good:
        raise ValueError("reply was broken and no complete story could be saved")
    return good, damaged


def parse_stories(reply, n_items):
    """Pull the list of stories out of the AI's reply. Raises ValueError if it is unusable."""
    return parse_reply(reply, n_items)[0]


# ---------------------------------------------------------------- the checks
SPELLED = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "hundred": None, "thousand": None, "million": None,
    "billion": None, "trillion": None, "dozen": None,
}  # fmt: skip
DATE_WORDS = {  # "may" and "march" are left out on purpose: they are also normal English words
    "january", "february", "april", "june", "july", "august", "september", "october",
    "november", "december", "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday",
}  # fmt: skip
# "March" and "May" are only treated as dates after a time word ("in March", "since May"),
# because they are also normal English words ("may", "march").
AMBIGUOUS_MONTH = re.compile(
    r"\b(?:in|on|since|until|by|during|from|before|after|of|early|late|mid)[\s-]+(March|May)\b"
)


def _numbers(text):
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,.]*", text)}


def _stem(word):
    return word[:-1] if word.endswith("s") and len(word) > 3 else word


def _stems(text):
    return {_stem(w) for w in re.findall(r"[a-z]+", text.lower())}


def numbers_ok(ai_text, item):
    """Guard against invented facts: every number the AI wrote must exist in the source text."""
    return _numbers(ai_text) <= _numbers(item["title"] + " " + item["summary"])


def is_unsupported(sentence, source_numbers, source_stems):
    """True if the sentence holds a number, a spelled-out number, a month or a weekday that the source does not have."""
    if not _numbers(sentence) <= source_numbers:
        return True
    for word in re.findall(r"[a-z]+", sentence.lower()):
        stem = _stem(word)
        if stem in SPELLED or word in SPELLED:
            value = SPELLED.get(word, SPELLED.get(stem))
            if stem in source_stems or word in source_stems:
                continue
            if value is not None and str(value) in source_numbers:
                continue
            return True
        if word in DATE_WORDS and word not in source_stems:
            return True
    for month in AMBIGUOUS_MONTH.findall(sentence):
        if month.lower() not in source_stems:
            return True
    return False


def split_sentences(paragraph):
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"\u201c\u2018'(\[])", paragraph.strip())
    return [p for p in parts if p.strip()]


def keep_supported(text, source, drop_quotes=False):
    """Remove only the sentences that break the fact rules; keep the rest. Returns (text, removed)."""
    numbers, stems = _numbers(source), _stems(source)
    paragraphs, removed = [], 0
    for para in re.split(r"\n\s*\n", text.replace("\\n", "\n")):
        kept = []
        for sentence in split_sentences(para):
            bad = is_unsupported(sentence, numbers, stems)
            if drop_quotes and re.search(r"[\"\u201c\u201d]", sentence):
                bad = True  # analysis must never put words in anybody's mouth
            if bad:
                removed += 1
            else:
                kept.append(sentence)
        if kept:
            paragraphs.append(" ".join(kept))
    return "\n\n".join(paragraphs), removed


# ---- capital letters ----
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*")
COMMON = {  # short or everyday words that must never be forced into capitals
    "it", "us", "as", "is", "in", "an", "am", "be", "or", "so", "to", "no", "on", "if",
    "by", "at", "up", "do", "go", "we", "he", "me", "my", "hi", "id", "ok", "are", "all",
    "can", "has", "new", "not", "now", "one", "out", "his", "her", "our", "who", "why",
    "how", "may", "you", "for", "and", "the", "but", "get", "got", "use", "its", "yes",
    "own", "off", "any", "via", "per", "free", "top", "best", "big", "win", "live", "hot",
    "open", "full", "only", "next", "rest", "more", "last", "jobs", "news", "sale",
    "hiring", "urgent", "alert", "breaking", "apply", "today",
}  # fmt: skip


def special_forms(text):
    """{'github': 'GitHub', 'nvidia': 'NVIDIA'} - words whose capital letters carry meaning."""
    letters = [c for c in text if c.isalpha()]
    shouting = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.6
    forms = {}
    for token in _TOKEN.findall(text):
        low = token.lower()
        if len(token) < 2 or low in COMMON:
            continue
        mixed = any(c.isupper() for c in token[1:]) and any(c.islower() for c in token)
        shout = token.isupper() and not shouting and len(token) >= 2
        if mixed or shout:
            forms.setdefault(low, token)
    return forms


def restore_case(text, forms):
    """Put the source's capital letters back (Github -> GitHub, Openai -> OpenAI, Nasa -> NASA)."""

    def fix(match):
        token = match.group(0)
        form = forms.get(token.lower())
        if not form or token == form:
            return token
        if (
            form.isupper() and token.islower()
        ):  # an everyday word such as "rest": leave it alone
            return token
        return form

    return _TOKEN.sub(fix, text)


def cap_text(text, limit):
    """Cut a long text at the end of a sentence (never in the middle of a word)."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind(".\n"))
    if end >= limit * 0.5:
        return cut[: end + 1].strip()
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "..."


def valid_entity(entity, source):
    """The company/product the AI names must really appear in the source (else it is invented: dropped)."""
    entity = entity.strip()
    if not (2 <= len(entity) <= 40) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9 &.+'\-]*", entity
    ):
        return ""
    found = re.search(re.escape(entity), source, flags=re.I)
    return found.group(0) if found else ""


def clean_deck(deck, headline, source, forms):
    """The one-sentence line under a headline: first sentence only, fact-checked, not a copy of the headline."""
    sentences = split_sentences(restore_case(deck, forms))
    if not sentences:
        return ""
    text, _ = keep_supported(sentences[0], source)
    text = cap_text(text, config.DECK_MAX_CHARS)
    if (
        len(text) < 20
        or SequenceMatcher(None, text.lower(), headline.lower()).ratio() > 0.8
    ):
        return ""
    return text


def valid_figure(figure, label, source, forms):
    """(figure, label) for the 'Day in numbers' panel, or ("", ""). The figure must appear in the
    source exactly as written, so it can never be invented; years and plain 1-2 digit counts are too weak.
    """
    figure = " ".join(figure.split())
    squashed = " ".join(source.split()).lower()
    if (
        not (1 <= len(figure) <= 14)
        or not re.search(r"\d", figure)
        or figure.lower() not in squashed
    ):
        return "", ""
    if re.fullmatch(r"(19|20)\d\d|\d{1,2}", figure):
        return "", ""
    label, _ = keep_supported(restore_case(label, forms), source, drop_quotes=True)
    label = cap_text(label.replace("\n", " "), 90).rstrip(".")
    return (figure, label) if len(label) >= 8 else ("", "")


# ---------------------------------------------------------------- building stories
def _story(
    item,
    headline,
    body,
    impact="",
    entity="",
    ai=True,
    deck="",
    figure="",
    figure_label="",
):
    return {
        "headline": headline,
        "deck": deck,
        "body": body,
        "impact": impact,
        "entity": entity,
        "figure": figure,
        "figure_label": figure_label,
        "image_url": item.get("image_url", ""),
        "image_alt": item.get("image_alt", ""),
        "source": item["source"],
        "link": item["link"],
        "ai": ai,
        "title_key": item["title"],
    }


def plain_story(item):
    """Used when the AI is down or breaks a rule: show the original words, shortened."""
    body = cap_text(item["summary"], config.PLAIN_MAX_CHARS) if item["summary"] else ""
    return _story(
        item, item["title"], body or "Open the link to read the full story.", ai=False
    )


def make_story(parsed, item, rich=True, section=""):
    """Check one AI story against its source item. Returns a finished story, or None if nothing usable is left."""
    source = item["title"] + " " + item["summary"]
    forms = {**special_forms(item["title"]), **special_forms(item["summary"])}
    headline = restore_case(parsed["headline"], forms)
    if is_unsupported(headline, _numbers(source), _stems(source)):
        headline = item["title"]
    body, _ = keep_supported(restore_case(parsed["body"], forms), source)
    if not body:
        return None
    body = cap_text(body, config.BODY_MAX_CHARS)
    impact = ""
    if rich and prompts.wants_impact(section, item) and parsed.get("impact"):
        impact, _ = keep_supported(
            restore_case(parsed["impact"], forms), source, drop_quotes=True
        )
        impact = cap_text(impact, config.IMPACT_MAX_CHARS) if len(impact) >= 40 else ""
    entity = valid_entity(parsed.get("entity", ""), source) if rich else ""
    deck = clean_deck(parsed.get("deck", ""), headline, source, forms) if rich else ""
    figure, figure_label = (
        valid_figure(
            parsed.get("figure", ""), parsed.get("figure_label", ""), source, forms
        )
        if rich
        else ("", "")
    )
    return _story(
        item, headline, body, impact, entity, True, deck, figure, figure_label
    )


def _shrink(item, chars=700):
    """A copy of the item with shorter text (used for the automatic short retry)."""
    small = dict(item)
    small["summary"] = item["summary"][:chars]
    return small


def _write(section, items, rich):
    """One AI request. Returns (stories_or_None, damaged, reply_exists)."""
    reply = llm.ask_llm(
        prompts.system_prompt(rich), prompts.build_user_prompt(section, items, rich)
    )
    if not reply:
        return None, False, False
    try:
        parsed, damaged = parse_reply(reply, len(items))
    except (ValueError, json.JSONDecodeError) as e:
        print(f"    could not read AI reply ({e})")
        return None, False, True
    return parsed, damaged, True


def _summarise_batch(section, items):
    rich = not config.SHORT_MODE
    parsed, damaged, got_reply = _write(section, items, rich)
    if parsed is None and got_reply and rich and not llm.is_exhausted():
        print("    trying once more with the short writing rules")
        items = [_shrink(it) for it in items]
        rich = False
        parsed, damaged, got_reply = _write(section, items, rich)
    if parsed is None:
        return [plain_story(it) for it in items]
    stories, returned = [], set()
    for s in parsed:
        item = items[s["id"] - 1]
        returned.add(s["id"])
        story = make_story(s, item, rich, section)
        if story is None:
            print(f"    fact check removed every sentence: {item['title'][:50]}")
            story = plain_story(item)
        stories.append(story)
    if (
        damaged
    ):  # the reply was cut off: the items it never reached are shown as plain text
        stories += [
            plain_story(it) for n, it in enumerate(items, 1) if n not in returned
        ]
    return stories


def summarise_section(section, items):
    """Return finished stories for one section. Never raises; always returns something."""
    stories = []
    for start in range(0, len(items), max(1, config.BATCH_SIZE)):
        stories += _summarise_batch(section, items[start : start + config.BATCH_SIZE])
    if (
        not stories and items
    ):  # AI skipped everything: show the top items rather than an empty section
        stories = [plain_story(it) for it in items[:3]]
    return stories
