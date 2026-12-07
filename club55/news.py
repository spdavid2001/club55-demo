"""Three daily headlines (business, Venezuela, Israel) via Google News RSS.

No API key needed. Each topic yields at most one headline in the ticket's
language. Any failure for a topic just drops that line, and if every topic
fails the ticket prints without a news section.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET

import httpx

MAX_HEADLINE_CHARS = 150

# Google News edition parameters per ticket language.
_EDITIONS = {
    "es": "hl=es-419&gl=US&ceid=US:es-419",
    "en": "hl=en-US&gl=US&ceid=US:en",
}


@dataclass(frozen=True)
class Topic:
    key: str
    label_es: str
    label_en: str
    # None means the Google News "Business" section; otherwise a search query.
    query: str | None


TOPICS: tuple[Topic, ...] = (
    Topic("business", "NEGOCIOS", "BUSINESS", None),
    Topic("venezuela", "VENEZUELA", "VENEZUELA", "Venezuela"),
    Topic("israel", "ISRAEL", "ISRAEL", "Israel"),
)


@dataclass(frozen=True)
class NewsItem:
    topic: str
    label: str
    headline: str
    source: str


def feed_url(topic: Topic, language: str) -> str:
    edition = _EDITIONS.get(language, _EDITIONS["es"])
    if topic.query is None:
        return f"https://news.google.com/rss/headlines/section/topic/BUSINESS?{edition}"
    q = quote_plus(f"{topic.query} when:1d")
    return f"https://news.google.com/rss/search?q={q}&{edition}"


def _clean_headline(title: str, source: str) -> str:
    """Strip Google's trailing ' - Source' and cap the length for thermal paper."""
    text = " ".join((title or "").split())
    if source and text.endswith(f" - {source}"):
        text = text[: -len(f" - {source}")].rstrip()
    elif " - " in text:
        text = text.rsplit(" - ", 1)[0].rstrip()
    if len(text) > MAX_HEADLINE_CHARS:
        text = text[: MAX_HEADLINE_CHARS - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


def parse_feed(xml_text: str) -> list[tuple[str, str]]:
    """Return (headline, source) pairs from a Google News RSS document, in feed order."""
    root = ET.fromstring(xml_text)
    out: list[tuple[str, str]] = []
    for item in root.iter("item"):
        source = (item.findtext("source") or "").strip()
        headline = _clean_headline(item.findtext("title") or "", source)
        if headline:
            out.append((headline, source))
    return out


def fetch_daily_news(language: str = "es", timeout: float = 4.0) -> list[NewsItem]:
    """Fetch one headline per topic. Never raises; failed topics are skipped."""
    spanish = language != "en"
    items: list[NewsItem] = []
    seen: set[str] = set()
    headers = {"User-Agent": "Mozilla/5.0 (club55 daily ticket)"}
    with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
        for topic in TOPICS:
            try:
                resp = client.get(feed_url(topic, language))
                resp.raise_for_status()
                entries = parse_feed(resp.text)
            except Exception:
                continue
            for headline, source in entries:
                key = headline.casefold()
                if key in seen:
                    continue  # e.g. one story leading both Business and Venezuela
                seen.add(key)
                items.append(
                    NewsItem(
                        topic=topic.key,
                        label=topic.label_es if spanish else topic.label_en,
                        headline=headline,
                        source=source,
                    )
                )
                break
    return items


def news_to_json(items: list[NewsItem]) -> str:
    return json.dumps([asdict(i) for i in items], ensure_ascii=False)


def news_from_json(raw: str) -> list[NewsItem]:
    try:
        return [NewsItem(**d) for d in json.loads(raw or "[]")]
    except Exception:
        return []
