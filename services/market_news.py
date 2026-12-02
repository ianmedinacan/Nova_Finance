"""
services/market_news.py
-----------------------
Noticias que pueden mover la bolsa.

Cada MARKET_NEWS_INTERVAL segundos:
  1. Lee feeds de mercado (Google News es/en, Yahoo Finance) + noticias de
     cada acción de tu lista.
  2. Quita repetidos (misma nota en varios medios) y lo ya visto.
  3. Califica el impacto 1-5:
       - Filtro rápido por palabras clave (Fed, Banxico, inflación, aranceles,
         resultados, rebaja de calificación...) + menciones de TUS acciones.
       - Si hay IA, Claude califica los candidatos y explica el porqué.
  4. Solo te avisa si el impacto >= MARKET_ALERT_MIN_IMPACT, con un máximo
     de MARKET_ALERTS_PER_HOUR avisos por hora. Lo demás queda guardado para
     el chat y los resúmenes semanales.
"""

import json
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone

from config import settings
from services import db
from services.rss import (NewsItem, fetch_feed, google_news_url, similar,
                          yahoo_ticker_feed)
from services.watchlist import name_terms

_LOG_PATH = settings.DATA_DIR / "market_news.json"
_LOG_DAYS = 8          # guarda una semana larga para el resumen del viernes
_SEEN_MAX = 3000

DEFAULT_FEEDS = [
    google_news_url("bolsa OR BMV OR \"Wall Street\" OR Banxico OR peso when:1d", "es"),
    google_news_url("stocks OR \"stock market\" OR Fed OR \"S&P 500\" OR Nasdaq when:1d", "en"),
    "https://finance.yahoo.com/news/rssindex",
]

# (patrón, peso). Pesos altos = suele mover índices completos.
IMPACT_KEYWORDS: list[tuple[str, float]] = [
    # Bancos centrales y tasas
    (r"\b(fed|fomc|reserva federal|powell)\b", 4),
    (r"\b(banxico|banco de méxico)\b", 3.5),
    (r"\b(tasas?( de interés)?|interest rates?|rate (cut|hike)s?|recorte de tasas|alza de tasas)\b", 3),
    (r"\b(bce|ecb|boj|banco de japón|bank of japan)\b", 2),
    # Datos macro
    (r"\b(inflaci[oó]n|cpi|pce|ipc|precios al consumidor)\b", 3),
    (r"\b(n[oó]minas|payrolls?|desempleo|unemployment|jobs report|empleo)\b", 2.5),
    (r"\b(pib|gdp|recesi[oó]n|recession)\b", 3),
    (r"\b(treasury|bonos del tesoro|yields?|rendimientos?)\b", 2),
    # Política comercial / geopolítica
    (r"\b(aranceles?|tariffs?|guerra comercial|trade war|t-mec|usmca)\b", 3.5),
    (r"\b(sanciones?|sanctions?|guerra|war|invasi[oó]n|ataque|missile|misil)\b", 2.5),
    (r"\b(shutdown|cierre de gobierno|techo de deuda|debt ceiling)\b", 3),
    (r"\b(elecci[oó]n|election|reforma judicial)\b", 1.5),
    # Energía y divisas
    (r"\b(opep|opec|petr[oó]leo|crude|brent|wti)\b", 2),
    (r"\b(peso mexicano|tipo de cambio|d[oó]lar|usd/?mxn|devaluaci[oó]n)\b", 2),
    # Empresas
    (r"\b(resultados|earnings|ganancias trimestrales|reporte trimestral|guidance|pron[oó]stico)\b", 2.5),
    (r"\b(downgrade|upgrade|rebaja|eleva(n)? (la )?calificaci[oó]n|price target|precio objetivo)\b", 2),
    (r"\b(fusi[oó]n|adquisici[oó]n|merger|acquisition|takeover|compra de)\b", 2),
    (r"\b(quiebra|bankruptcy|chapter 11|default|impago)\b", 3.5),
    (r"\b(despidos|layoffs?|huelga|strike|recall|retiro del mercado)\b", 1.5),
    (r"\b(sec|antimonopolio|antitrust|demanda|lawsuit|multa|fine)\b", 1.5),
    (r"\b(split|recompra|buyback|dividendo|dividend)\b", 1.5),
    # Movimiento de mercado explícito
    (r"\b(desploma|se hunde|plunges?|tumbles?|soars?|se dispara|r[eé]cord|crash|selloff|sell-off|rally)\b", 2.5),
    (r"\b(volatilidad|vix|p[aá]nico|panic)\b", 2),
    (r"\b(nvidia|apple|microsoft|amazon|alphabet|google|meta|tesla|magnificent seven|siete magn[ií]ficas)\b", 1.5),
]
_COMPILED = [(re.compile(p, re.I), w) for p, w in IMPACT_KEYWORDS]

# Ruido típico (consejos, listas, horóscopos financieros...).
_NOISE = re.compile(
    r"\b(c[oó]mo ahorrar|tips?|consejos|hor[oó]scopo|quiz|podcast|webinar|"
    r"best stocks to buy|acciones para comprar|should you buy|is it time to buy|"
    r"motley fool|zacks rank)\b", re.I)


def keyword_score(title: str, summary: str = "") -> float:
    text = f"{title} {summary[:200]}"
    score = 0.0
    for rx, w in _COMPILED:
        if rx.search(text):
            score += w
    if _NOISE.search(title):
        score -= 3
    return score


def watch_hits(text: str, terms: dict[str, list[str]]) -> list[str]:
    """¿Qué acciones de la lista menciona el titular?"""
    hits = []
    for symbol, words in terms.items():
        for w in words:
            if w.isupper() and len(w) <= 6:
                # Símbolos: palabra completa y en mayúsculas (evita 'META' vs 'meta').
                if re.search(rf"(?<![A-Za-z])\$?{re.escape(w)}(?![A-Za-z])", text):
                    hits.append(symbol)
                    break
            elif re.search(rf"\b({re.escape(w)}|{re.escape(w.upper())})\b", text):
                # Nombres: respetando mayúsculas ("Meta" la empresa, no "la meta").
                hits.append(symbol)
                break
    return hits


def score_to_impact(score: float) -> int:
    if score >= 8:
        return 5
    if score >= 6:
        return 4
    if score >= 4:
        return 3
    if score >= 2:
        return 2
    return 1


class MarketNewsService:
    def __init__(self, watchlist, brain=None, on_alert=None):
        """on_alert(items: list[NewsItem]) se llama con las noticias a avisar."""
        self._watch = watchlist
        self._brain = brain
        self._on_alert = on_alert
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._log: list[NewsItem] = []        # noticias calificadas (impacto >= 2)
        self._alert_times: deque[float] = deque()
        self._first_run = True
        self._load()

    # ------------------------------------------------------------ persistencia (SQLite)
    # En memoria: las últimas _LOG_DAYS (resúmenes y alertas). En la base: NEWS_DB_DAYS (90 por defecto),
    # para consultarlas después o analizarlas en MotherDuck.
    _COLS = ("title", "link", "source", "published", "summary", "score", "impact", "assets", "direction",
             "why", "watch_hits")

    def _load(self):
        self._db = db.for_path(_LOG_PATH)
        if not self._db.count("news", None) and not self._db.count("news_seen", None) and _LOG_PATH.exists():
            self._migrate()
        try:
            cutoff = time.time() - _LOG_DAYS * 86400
            self._seen = {r["key"]: float(r["ts"]) for r in
                          self._db.rows("SELECT key, ts FROM news_seen WHERE ts >= ?", (cutoff,))}
            since = datetime.fromtimestamp(cutoff, timezone.utc).isoformat()
            rows = self._db.rows("SELECT * FROM news WHERE published >= ? OR (published IS NULL AND logged_at >= ?) "
                                 "ORDER BY logged_at, rowid", (since, since))
            self._log = [self._item(r) for r in rows]
            # Si ya teníamos historial, no hace falta el "primer arranque silencioso".
            self._first_run = not self._seen
        except Exception as e:
            print(f"[MarketNews] no pude leer la base: {e}")

    @staticmethod
    def _item(r) -> NewsItem:
        d = {k: r[k] for k in r.keys()}
        d["assets"] = db.loads(d.get("assets"), []) or []
        d["watch_hits"] = db.loads(d.get("watch_hits"), []) or []
        it = NewsItem.from_dict(d)
        it.summary = d.get("summary") or ""
        return it

    def _write(self, c, items, seen: dict, logged_at: str):
        for n in items:
            d = n.to_dict()
            c.execute("INSERT INTO news (key, title, link, source, published, summary, score, impact, assets, "
                      "direction, why, watch_hits, logged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET impact = excluded.impact, score = excluded.score, "
                      "assets = excluded.assets, direction = excluded.direction, why = excluded.why, "
                      "watch_hits = excluded.watch_hits",
                      (n.key, d["title"], d["link"], d["source"], d["published"], (n.summary or "")[:600],
                       d["score"], d["impact"], db.dumps(d["assets"]), d["direction"], d["why"],
                       db.dumps(d["watch_hits"]), logged_at))
        c.executemany("INSERT OR REPLACE INTO news_seen (key, ts) VALUES (?, ?)", list(seen.items()))

    def _migrate(self):
        try:
            data = json.loads(_LOG_PATH.read_text(encoding="utf-8"))
            seen = {k: float(v) for k, v in data.get("seen", {}).items()}
            items = list({n.key: n for n in (NewsItem.from_dict(d) for d in data.get("log", []))}.values())
        except Exception as e:
            print(f"[DB] market_news.json ilegible, no se migra: {e}")
            return
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        def do():
            with self._db.tx() as c:
                self._write(c, items, seen, now)
        db.migrate(_LOG_PATH, "Noticias", do, len(items) + len(seen),
                   lambda: self._db.count("news", None) + self._db.count("news_seen", None))

    def _save(self):
        cutoff = time.time() - _LOG_DAYS * 86400
        with self._lock:
            self._seen = {k: t for k, t in self._seen.items() if t >= cutoff}
            if len(self._seen) > _SEEN_MAX:
                self._seen = dict(sorted(self._seen.items(), key=lambda kv: kv[1])[-_SEEN_MAX:])
            now = datetime.now(timezone.utc)
            self._log = [n for n in self._log if n.age_hours(now) <= _LOG_DAYS * 24]
            items, seen = list(self._log), dict(self._seen)
        try:
            keep = (now.timestamp() - settings.NEWS_DB_DAYS * 86400)
            keep_iso = datetime.fromtimestamp(keep, timezone.utc).isoformat()
            with self._db.tx() as c:
                self._write(c, items, seen, now.isoformat(timespec="seconds"))
                c.execute("DELETE FROM news_seen WHERE ts < ?", (cutoff,))
                c.execute("DELETE FROM news WHERE COALESCE(published, logged_at) < ?", (keep_iso,))
        except Exception as e:
            print(f"[MarketNews] no pude guardar: {e}")

    # ------------------------------------------------------------ ciclo
    def start(self):
        if not settings.MARKET_ENABLED:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="market-news")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(20)   # deja que la app arranque tranquila
        while not self._stop.is_set():
            try:
                self.scan(alert=True)
            except Exception as e:
                print(f"[MarketNews] {e}")
            self._stop.wait(max(120, settings.MARKET_NEWS_INTERVAL))

    # ------------------------------------------------------------ lógica
    def _feeds(self) -> list[str]:
        feeds = list(settings.MARKET_NEWS_FEEDS or DEFAULT_FEEDS)
        for item in self._watch.items()[:15]:
            sym, name = item["symbol"], item.get("name") or ""
            feeds.append(yahoo_ticker_feed(sym))
            q = f"\"{name.split(',')[0]}\"" if name and name != sym else sym.split(".")[0]
            lang = "es" if sym.endswith(".MX") else "en"
            feeds.append(google_news_url(f"{q} acciones OR stock when:2d"
                                         if lang == "en" else f"{q} acciones when:2d", lang))
        return feeds

    def _collect(self, feeds: list[str]) -> list[NewsItem]:
        items: list[NewsItem] = []
        for url in feeds:
            if self._stop.is_set():
                break
            items.extend(fetch_feed(url))
        # Quita duplicados cercanos (misma nota en varios medios).
        unique: list[NewsItem] = []
        for it in sorted(items, key=lambda n: n.published or datetime.min.replace(tzinfo=timezone.utc),
                         reverse=True):
            if any(it.key == u.key or similar(it.title, u.title) for u in unique):
                continue
            unique.append(it)
        return unique

    def scan(self, alert: bool = True) -> list[NewsItem]:
        """Revisa feeds, califica lo nuevo y (opcional) avisa. Devuelve lo calificado."""
        terms = self._watch.match_terms()
        fresh = []
        now = datetime.now(timezone.utc)
        for it in self._collect(self._feeds()):
            if it.key in self._seen:
                continue
            if any(similar(it.title, n.title) for n in self._log[-300:]):
                self._seen[it.key] = time.time()
                continue
            if it.published and it.age_hours(now) > 72:
                self._seen[it.key] = time.time()
                continue
            it.watch_hits = watch_hits(f"{it.title} {it.summary[:200]}", terms)
            it.score = keyword_score(it.title, it.summary) + (3 if it.watch_hits else 0)
            fresh.append(it)

        for it in fresh:
            self._seen[it.key] = time.time()

        candidates = [it for it in fresh if it.score >= 2 or it.watch_hits]
        candidates.sort(key=lambda n: n.score, reverse=True)
        candidates = candidates[:25]
        self._rate(candidates, terms)

        rated = [it for it in candidates if it.impact >= 2]
        with self._lock:
            self._log.extend(rated)
        self._save()

        if alert and not self._first_run:
            self._maybe_alert(rated)
        self._first_run = False
        return rated

    def _rate(self, items: list[NewsItem], terms: dict[str, list[str]]):
        """Pone impacto 1-5. Con IA si está disponible; si no, por palabras clave."""
        for it in items:
            it.impact = score_to_impact(it.score)
            it.assets = list(it.watch_hits)
        if not items or not settings.MARKET_NEWS_USE_AI or not self._brain or not self._brain.is_ready():
            return
        if settings.in_quiet_hours():
            return       # de noche basta el filtro por palabras clave (ahorra IA)
        # Solo pasan a la IA los que tienen señales claras (ahorra tokens).
        items = [it for it in items if it.score >= 3 or it.watch_hits][:15]
        if not items:
            return
        watch_desc = ", ".join(f"{s} ({(w[1] if len(w) > 1 else w[0]) if w else s})"
                               for s, w in terms.items()) or "(vacía)"
        lines = "\n".join(f"{i}. {it.title} [{it.source}]" for i, it in enumerate(items))
        system = (
            "Eres analista de mercados. Calificas titulares según su posible impacto en la bolsa "
            "(acciones de EE.UU. y México) en las próximas horas o días. Escala: 1 irrelevante; "
            "2 menor; 3 moderado (un sector o una empresa mediana); 4 alto (mueve índices, una "
            "megaempresa, o una acción de la lista del usuario de forma notable); 5 muy alto "
            "(sorpresa de la Fed/Banxico, crisis, guerra, dato macro clave muy fuera de lo esperado). "
            "Sé estricto: la mayoría de titulares son 1-2. Opiniones, listas de 'acciones para "
            "comprar' y notas viejas son 1. Responde SOLO con JSON válido."
        )
        user = (
            f"Lista del usuario: {watch_desc}\n\nTitulares:\n{lines}\n\n"
            'Devuelve: [{"i":0,"impacto":3,"activos":["AAPL","S&P 500"],'
            '"direccion":"alcista|bajista|incierto","porque":"máx 14 palabras en español"}] '
            "con un objeto por titular."
        )
        result = self._brain.complete_json(system, user, max_tokens=2200)
        if not isinstance(result, list):
            return
        for r in result:
            try:
                it = items[int(r.get("i"))]
            except Exception:
                continue
            try:
                it.impact = max(1, min(5, int(r.get("impacto", it.impact))))
            except Exception:
                pass
            assets = [str(a) for a in (r.get("activos") or []) if a]
            it.assets = list(dict.fromkeys(it.watch_hits + assets))[:5]
            it.direction = str(r.get("direccion") or "")[:12]
            it.why = str(r.get("porque") or "")[:140]

    def _maybe_alert(self, rated: list[NewsItem]):
        if not self._on_alert:
            return
        mode = settings.NEWS_REALTIME
        if mode in ("no", "off", "nunca", "false"):
            return                       # todo llega en el resumen de la noche
        urgent_only = mode.startswith("urgent")
        min_imp = 5 if urgent_only else settings.MARKET_ALERT_MIN_IMPACT
        now = datetime.now(timezone.utc)
        to_alert = [it for it in rated
                    if (it.impact >= min_imp or (not urgent_only and it.watch_hits and it.impact >= min_imp - 1))
                    and it.age_hours(now) <= settings.MARKET_NEWS_MAX_AGE_H]
        if not to_alert:
            return
        # Límite por hora.
        t = time.time()
        while self._alert_times and t - self._alert_times[0] > 3600:
            self._alert_times.popleft()
        room = max(0, settings.MARKET_ALERTS_PER_HOUR - len(self._alert_times))
        if room == 0:
            return
        to_alert.sort(key=lambda n: (n.impact, bool(n.watch_hits)), reverse=True)
        # Un solo aviso agrupado cuenta como uno.
        self._alert_times.append(t)
        self._on_alert(to_alert[:3])

    # ------------------------------------------------------------ consultas
    def recent(self, hours: float = 24, min_impact: int = 3, symbols: list[str] | None = None,
               limit: int = 8) -> list[NewsItem]:
        now = datetime.now(timezone.utc)
        with self._lock:
            items = [n for n in self._log
                     if n.age_hours(now) <= hours and n.impact >= min_impact]
        if symbols:
            wanted = {s.upper() for s in symbols}
            items = [n for n in items if wanted & {a.upper() for a in n.watch_hits + n.assets}]
        items.sort(key=lambda n: (n.impact, n.published or now), reverse=True)
        return items[:limit]

    def ticker_headlines(self, symbol: str, name: str = "", hours: float = 96,
                         limit: int = 2) -> list[NewsItem]:
        """Noticias de una acción (para los resúmenes). Primero lo ya guardado,
        si no alcanza, busca en vivo."""
        found = self.recent(hours=hours, min_impact=1, symbols=[symbol], limit=limit)
        if len(found) >= limit:
            return found
        terms = {symbol: name_terms(symbol, name)}
        now = datetime.now(timezone.utc)
        live = []
        feeds = [yahoo_ticker_feed(symbol)]
        q = f"\"{name.split(',')[0]}\"" if name and name != symbol else symbol.split(".")[0]
        feeds.append(google_news_url(f"{q} acciones", "es" if symbol.endswith(".MX") else "en"))
        for url in feeds:
            for it in fetch_feed(url, limit=15):
                if it.published and it.age_hours(now) > hours:
                    continue
                if any(similar(it.title, f.title) for f in found + live):
                    continue
                it.watch_hits = watch_hits(it.title, terms) or [symbol]
                it.score = keyword_score(it.title, it.summary)
                it.impact = score_to_impact(it.score)
                live.append(it)
        live.sort(key=lambda n: (n.score, n.published or now), reverse=True)
        return (found + live)[:limit]

    def describe_recent(self, hours: float = 24) -> str:
        """Texto para la herramienta get_market_news de la IA."""
        items = self.recent(hours=hours, min_impact=3, limit=8)
        if not items:
            return (f"No tengo noticias de impacto (>=3) en las últimas {int(hours)} h. "
                    "Puede que el servicio aún no haya revisado los feeds.")
        return "\n".join(format_item(n, with_link=True) for n in items)


_ARROW = {"alcista": "▲", "bajista": "▼"}


def format_item(n: NewsItem, with_link: bool = False) -> str:
    stars = "●" * n.impact + "○" * (5 - n.impact)
    assets = f" [{', '.join(n.assets[:3])}]" if n.assets else ""
    arrow = _ARROW.get(n.direction, "")
    when = ""
    if n.published:
        local = n.published.astimezone()
        when = local.strftime(" %d/%m %H:%M")
    line = f"{stars} {arrow}{n.title}{assets} — {n.source}{when}"
    if n.why:
        line += f"\n   ↳ {n.why}"
    if with_link and n.link:
        line += f"\n   {n.link}"
    return line
