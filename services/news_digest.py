"""
services/news_digest.py
-----------------------
Resumen nocturno de noticias (por defecto 21:30, todos los días):

  1. Junta las noticias de mercado del día (las que ya calificó MarketNewsService)
     y baja en ese momento titulares de geopolítica y de México-EE.UU.
  2. Quita duplicados, las ordena por relevancia y le pasa las ~40 mejores a Claude.
  3. Claude escoge las 5-7 más importantes, las resume en una o dos frases, explica por qué
     importan para los mercados o tu portafolio, y escribe un resumen geopolítico.
  4. Los links salen siempre de los feeds originales (Claude solo elige el número de nota),
     así que nunca hay links inventados.

Sin IA, manda las más relevantes por palabras clave, también con link.
"""

import json
import re
from datetime import date, datetime, timezone

from config import settings
from services import db
from services.market_news import _NOISE, DEFAULT_FEEDS, keyword_score, watch_hits
from services.rss import NewsItem, fetch_feed, google_news_url, similar

_PATH = settings.DATA_DIR / "news_digest.json"
DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]

GEO_FEEDS = [
    google_news_url("geopolítica OR aranceles OR sanciones OR \"Medio Oriente\" OR Ucrania OR Rusia OR China "
                    "OR Taiwán OR OTAN OR Irán OR Israel when:1d", "es"),
    google_news_url("geopolitics OR tariffs OR sanctions OR ceasefire OR Ukraine OR Russia OR China OR Taiwan "
                    "OR NATO OR Iran OR Israel when:1d", "en"),
    google_news_url("México \"Estados Unidos\" OR T-MEC OR Sheinbaum OR remesas OR frontera OR Banxico OR "
                    "\"peso mexicano\" when:1d", "es"),
]

_GEO_WORDS = re.compile(
    r"\b(geopol|arancel|tariff|sancion|sanction|guerra|war|ceasefire|alto el fuego|otan|nato|ucrania|ukraine|"
    r"rusia|russia|china|taiw[aá]n|ir[aá]n|israel|gaza|medio oriente|middle east|t-mec|usmca|frontera|"
    r"border|migra|remesas|cumbre|summit|elecci|election|diplom)", re.I)


def _md_escape(text: str) -> str:
    """Evita que corchetes en un titular rompan el formato de link [texto](url)."""
    return str(text or "").replace("[", "(").replace("]", ")").strip()


def link(title: str, url: str) -> str:
    title = _md_escape(title)
    return f"[{title}]({url})" if url and url.startswith("http") else title


def _when(n: NewsItem) -> str:
    if not n.published:
        return ""
    return n.published.astimezone().strftime("%H:%M")


class NewsDigest:
    def __init__(self, news_service, watchlist, portfolio=None, brain=None):
        self._news = news_service
        self._watch = watchlist
        self._portfolio = portfolio
        self.brain = brain

    # ------------------------------------------------------------ candidatos
    def candidates(self, hours: float = 26, limit: int = 40) -> list[dict]:
        """Noticias del día, sin duplicados, ordenadas por relevancia."""
        now = datetime.now(timezone.utc)
        terms = self._watch.match_terms()
        pool: list[dict] = []

        def add(n: NewsItem, geo: bool, base: float):
            if not n.title or (n.published and n.age_hours(now) > hours) or _NOISE.search(n.title):
                return
            if any(similar(n.title, c["item"].title) for c in pool):
                return
            if not n.watch_hits:
                n.watch_hits = watch_hits(f"{n.title} {n.summary[:200]}", terms)
            if not n.score:
                n.score = keyword_score(n.title, n.summary) + (3 if n.watch_hits else 0)
            geo = geo or bool(_GEO_WORDS.search(n.title))
            rank = base + n.score + 2 * (n.impact or 0) + (2 if n.watch_hits else 0)
            pool.append({"item": n, "geo": geo, "rank": rank})

        # 1) lo que el servicio de mercado ya calificó hoy
        for n in self._news.recent(hours=hours, min_impact=1, limit=200):
            add(n, False, 2.0)
        # 2) titulares frescos: mercado + geopolítica + México
        for url in list(settings.MARKET_NEWS_FEEDS or DEFAULT_FEEDS):
            for n in fetch_feed(url, limit=30):
                add(n, False, 0.0)
        for url in GEO_FEEDS:
            for n in fetch_feed(url, limit=30):
                add(n, True, 1.0)

        pool.sort(key=lambda c: c["rank"], reverse=True)
        geo = [c for c in pool if c["geo"]][:14]
        rest = [c for c in pool if not c["geo"]][: max(0, limit - len(geo))]
        out = sorted(geo + rest, key=lambda c: c["rank"], reverse=True)
        return out[:limit]

    # ------------------------------------------------------------ resumen
    def _holdings(self) -> str:
        syms = []
        if self._portfolio is not None:
            syms = [p["symbol"] for p in self._portfolio.positions()]
        syms += [i["symbol"] for i in self._watch.items()]
        return ", ".join(dict.fromkeys(syms)) or "(sin portafolio cargado)"

    def build(self, today: date | None = None) -> dict:
        """Arma el resumen. Devuelve {"date", "text", "n_items", "ai"}."""
        today = today or date.today()
        cands = self.candidates()
        head = f"🌙 Resumen del día · {DIAS[today.weekday()]} {today.day} {MESES[today.month - 1]}"
        if not cands:
            text = head + "\n\nNo encontré noticias relevantes hoy (o no pude leer los feeds)."
            return {"date": today.isoformat(), "text": text, "n_items": 0, "ai": False}
        result = None
        if self.brain and self.brain.is_ready():
            result = self._ask_ai(cands)
        text = self._format_ai(head, cands, result) if result else self._format_plain(head, cands)
        return {"date": today.isoformat(), "text": text, "n_items": len(cands), "ai": bool(result)}

    def _ask_ai(self, cands: list[dict]) -> dict | None:
        lines = []
        for i, c in enumerate(cands):
            n = c["item"]
            tag = "GEO" if c["geo"] else "MERCADO"
            summ = re.sub(r"\s+", " ", n.summary or "")[:160]
            lines.append(f"{i}. [{tag}] {n.title} — {n.source} {_when(n)}" + (f" | {summ}" if summ else ""))
        system = (
            "Eres el editor de un boletín nocturno para un inversionista mexicano que invierte en la "
            "BMV y en EE.UU. Escoges lo más importante del día y lo explicas en español claro y breve. "
            "Usa SOLO la información de los titulares que te doy: no inventes cifras, fechas ni hechos. "
            "Prioriza lo que puede mover mercados, el peso, las tasas o las emisoras del usuario. "
            "Ignora notas de opinión, listas de consejos y notas repetidas. Responde SOLO con JSON válido."
        )
        user = (
            f"Emisoras del usuario: {self._holdings()}\n\nNoticias de hoy:\n" + "\n".join(lines) + "\n\n"
            "Devuelve este JSON:\n"
            '{"titular": "una frase que resuma el día",\n'
            ' "noticias": [{"i": 3, "titulo": "titular corto en español", "resumen": "1-2 frases", '
            '"importa": "por qué importa para mercados o para sus emisoras (máx 20 palabras)", '
            '"activos": ["FUNO11", "S&P 500"], "tono": "positivo|negativo|neutral"}],\n'
            ' "geopolitica": "resumen geopolítico del día en 3-5 frases, conectado con mercados y México",\n'
            ' "geo_refs": [5, 8],\n'
            ' "manana": "qué vigilar mañana, una frase (o vacío si no hay nada claro)"}\n'
            "Entre 5 y 7 noticias, de la más a la menos importante, sin repetir tema. "
            "geo_refs: los números de las notas en que se basa el resumen geopolítico (2 a 4)."
        )
        try:
            r = self.brain.complete_json(system, user, max_tokens=2500, fast=False)
        except Exception as e:
            print(f"[NewsDigest] IA: {e}")
            return None
        if not isinstance(r, dict) or not isinstance(r.get("noticias"), list) or not r["noticias"]:
            return None
        return r

    @staticmethod
    def _pick(cands, i):
        try:
            i = int(i)
        except Exception:
            return None
        return cands[i]["item"] if 0 <= i < len(cands) else None

    def _format_ai(self, head: str, cands: list[dict], r: dict) -> str:
        t = [head]
        if r.get("titular"):
            t.append(f"**{str(r['titular']).strip()}**")
        t += ["", "📰 Lo más importante"]
        used = set()
        num = 0
        for x in r["noticias"][:7]:
            n = self._pick(cands, x.get("i"))
            if n is None or n.key in used:
                continue
            used.add(n.key)
            num += 1
            tono = str(x.get("tono") or "").lower()
            mark = "🟢" if tono.startswith("pos") else ("🔴" if tono.startswith("neg") else "⚪")
            title = str(x.get("titulo") or n.title).strip()
            t.append(f"\n{num}. {mark} {link(title, n.link)}")
            if x.get("resumen"):
                t.append(str(x["resumen"]).strip())
            extra = str(x.get("importa") or "").strip()
            assets = [str(a) for a in (x.get("activos") or []) if a][:4]
            if extra or assets:
                t.append("↳ " + extra + (f" [{', '.join(assets)}]" if assets else ""))
            t.append(f"— {n.source}" + (f", {_when(n)}" if _when(n) else ""))
        if r.get("geopolitica"):
            t += ["", "🌍 Geopolítica", str(r["geopolitica"]).strip()]
            refs = []
            for i in (r.get("geo_refs") or [])[:4]:
                n = self._pick(cands, i)
                if n is not None and n.link:
                    refs.append(link(n.source or "nota", n.link))
            if refs:
                t.append("Para leer más: " + " · ".join(refs))
        if str(r.get("manana") or "").strip():
            t += ["", f"🔭 Mañana: {str(r['manana']).strip()}"]
        t += ["", "Toca un titular para abrir la nota. No es asesoría financiera."]
        return "\n".join(t)

    def _format_plain(self, head: str, cands: list[dict]) -> str:
        """Sin IA: las más relevantes por palabras clave."""
        market = [c["item"] for c in cands if not c["geo"]][:6]
        geo = [c["item"] for c in cands if c["geo"]][:4]
        t = [head, "", "📰 Lo más relevante"]
        for k, n in enumerate(market, 1):
            hits = f" [{', '.join(n.watch_hits[:3])}]" if n.watch_hits else ""
            t.append(f"{k}. {link(n.title, n.link)}{hits} — {n.source}")
        if geo:
            t += ["", "🌍 Geopolítica"]
            t += [f"• {link(n.title, n.link)} — {n.source}" for n in geo]
        t += ["", "(Sin IA: elegidas por palabras clave. Con la IA activa te llega resumido.)"]
        return "\n".join(t)

    # ------------------------------------------------------------ guardar
    def save(self, d: dict):
        """Guarda cada resumen en la tabla news_digests (uno por día; antes solo el último en un JSON)."""
        try:
            base = db.for_path(_PATH)
            with base.tx() as c:
                c.execute("INSERT OR REPLACE INTO news_digests (user, date, text, n_items, ai) VALUES (?, ?, ?, ?, ?)",
                          (db.USER, d.get("date") or "", d.get("text") or "", int(d.get("n_items") or 0),
                           1 if d.get("ai") else 0))
            db.archive_legacy(_PATH)            # el JSON viejo ya no hace falta
        except Exception as e:
            print(f"[Digest] no pude guardar: {e}")

    def last(self) -> dict | None:
        try:
            base = db.for_path(_PATH)
            rows = base.rows("SELECT * FROM news_digests WHERE user = ? ORDER BY date DESC LIMIT 1", (db.USER,))
            if rows:
                r = rows[0]
                return {"date": r["date"], "text": r["text"], "n_items": r["n_items"], "ai": bool(r["ai"])}
            if _PATH.exists():                  # resumen guardado por una versión anterior
                return json.loads(_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return None
