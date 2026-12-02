"""
services/rss.py
---------------
Lectura de feeds RSS con tiempo límite.

feedparser.parse(url) descarga sin timeout y puede dejar un hilo colgado
para siempre si el servidor no responde. Aquí descargamos con requests
(timeout) y solo usamos feedparser para interpretar el XML.
"""

import calendar
import hashlib
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

try:
    import feedparser
except Exception:  # pragma: no cover
    feedparser = None

# Para el monitoreo: última vez que un feed respondió bien.
STATS = {"last_ok": 0.0, "last_error": ""}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


@dataclass
class NewsItem:
    title: str
    link: str = ""
    source: str = ""
    published: datetime | None = None      # siempre en UTC
    summary: str = ""
    # Campos que llena el servicio de mercado:
    score: float = 0.0
    impact: int = 0
    assets: list[str] = field(default_factory=list)
    direction: str = ""
    why: str = ""
    watch_hits: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return title_key(self.title)

    def age_hours(self, now: datetime | None = None) -> float:
        if not self.published:
            return 0.0
        now = now or datetime.now(timezone.utc)
        return max(0.0, (now - self.published).total_seconds() / 3600)

    def to_dict(self) -> dict:
        return {
            "title": self.title, "link": self.link, "source": self.source,
            "published": self.published.isoformat() if self.published else None,
            "impact": self.impact, "assets": self.assets, "direction": self.direction,
            "why": self.why, "watch_hits": self.watch_hits, "score": self.score,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "NewsItem":
        pub = d.get("published")
        try:
            pub = datetime.fromisoformat(pub) if pub else None
        except Exception:
            pub = None
        return cls(title=d.get("title", ""), link=d.get("link", ""), source=d.get("source", ""),
                   published=pub, impact=int(d.get("impact") or 0), assets=d.get("assets") or [],
                   direction=d.get("direction", ""), why=d.get("why", ""),
                   watch_hits=d.get("watch_hits") or [], score=float(d.get("score") or 0))


_WORD = re.compile(r"[a-záéíóúñü0-9]+", re.I)


def tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if len(w) > 2}


def title_key(title: str) -> str:
    """Huella del titular (ignora mayúsculas, signos y la fuente)."""
    norm = " ".join(sorted(tokens(title)))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def similar(a: str, b: str, threshold: float = 0.6) -> bool:
    """¿Son casi el mismo titular? (misma nota en dos medios)."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= threshold


def google_news_url(query: str, lang: str = "es") -> str:
    """Feed RSS de una búsqueda en Google News (es = México, en = EE.UU.)."""
    q = urllib.parse.quote_plus(query)
    if lang == "en":
        return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
    return f"https://news.google.com/rss/search?q={q}&hl=es-419&gl=MX&ceid=MX:es-419"


def yahoo_ticker_feed(symbol: str) -> str:
    return (f"https://feeds.finance.yahoo.com/rss/2.0/headline?"
            f"s={urllib.parse.quote(symbol)}&region=US&lang=en-US")


def fetch_feed(url: str, timeout: float = 12, limit: int = 30) -> list[NewsItem]:
    """Descarga y parsea un feed. Nunca lanza excepción: devuelve [] si falla."""
    if feedparser is None:
        return []
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": UA})
        if resp.status_code != 200:
            STATS["last_error"] = f"HTTP {resp.status_code} en {url[:60]}"
            return []
        feed = feedparser.parse(resp.content)
    except Exception as e:
        STATS["last_error"] = str(e)[:200]
        return []
    if getattr(feed, "entries", None):
        STATS["last_ok"] = time.time()

    feed_title = (feed.feed.get("title") or "RSS") if getattr(feed, "feed", None) else "RSS"
    is_google = "news.google." in url
    out: list[NewsItem] = []
    for e in feed.entries[:limit]:
        title = (e.get("title") or "").strip()
        if not title:
            continue
        source = ""
        src = e.get("source")
        if isinstance(src, dict):
            source = src.get("title", "") or ""
        if is_google and " - " in title:
            # Google News pone "Titular - Medio" en el título.
            head, _, tail = title.rpartition(" - ")
            if head and len(tail) < 60:
                title, source = head.strip(), source or tail.strip()
        pub = None
        for k in ("published_parsed", "updated_parsed"):
            if e.get(k):
                try:
                    pub = datetime.fromtimestamp(calendar.timegm(e[k]), tz=timezone.utc)
                    break
                except Exception:
                    pass
        summary = re.sub(r"<[^>]+>", " ", e.get("summary", "") or "")
        summary = re.sub(r"\s+", " ", summary).strip()[:400]
        out.append(NewsItem(title=title, link=e.get("link", ""),
                            source=source or (feed_title if not is_google else "Google News"),
                            published=pub, summary=summary))
    return out
