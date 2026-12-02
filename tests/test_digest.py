import os, sys, time, json, tempfile
from datetime import datetime, timedelta, timezone, date
from pathlib import Path
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from services import telegram_bot as tg, news_digest as nd, market_news as mn
from services.rss import NewsItem
tmp = Path(tempfile.mkdtemp()); nd._PATH = tmp / "dg.json"

# ---- HTML de Telegram
h = tg.to_html("1. 🟢 [Fed recorta <tasas> & más](https://x.com/a?b=1&c=2)\n**Día rojo**\n```\nA < B\n```")
assert '<a href="https://x.com/a?b=1&amp;c=2">Fed recorta &lt;tasas&gt; &amp; más</a>' in h, h
assert "<b>Día rojo</b>" in h and "<pre>A &lt; B</pre>" in h
assert tg.to_html("[x](javascript:alert(1))") == "[x](javascript:alert(1))"     # solo http(s)
print("html ok")

now = datetime.now(timezone.utc)
def it(title, src, h_ago, link, summary=""):
    return NewsItem(title=title, link=link, source=src, published=now - timedelta(hours=h_ago), summary=summary)
MARKET = [it("La Fed recorta tasas 25 puntos base y el S&P 500 sube", "Reuters", 5, "https://r.com/fed"),
          it("Fibra Uno reporta alza en ocupación; FUNO11 sube 3%", "El Economista", 7, "https://ee.com/funo"),
          it("Peso mexicano se aprecia tras dato de inflación", "El Financiero", 3, "https://ef.com/peso"),
          it("5 acciones para comprar hoy según expertos", "Blog", 2, "https://b.com/tips"),
          it("Nota vieja de la semana pasada sobre petróleo", "X", 80, "https://x.com/old")]
GEO = [it("Estados Unidos anuncia nuevos aranceles a China", "AP", 6, "https://ap.com/aranceles"),
       it("Rusia y Ucrania acuerdan alto el fuego temporal", "BBC", 9, "https://bbc.com/ucrania"),
       it("Sheinbaum y Washington revisan el T-MEC", "Milenio", 4, "https://m.com/tmec"),
       it("La Fed recorta tasas 25 pb; S&P 500 sube", "Otro", 5, "https://dup.com/fed")]   # duplicado
def fake_fetch(url, timeout=12, limit=30):
    return [NewsItem(**{k: getattr(n, k) for k in ("title", "link", "source", "published", "summary")})
            for n in (GEO if url in nd.GEO_FEEDS else MARKET)]
nd.fetch_feed = fake_fetch

class W:
    def match_terms(self): return {"FUNO11.MX": ["FUNO11", "Fibra Uno"]}
    def items(self): return [{"symbol": "FUNO11.MX", "name": "Fibra Uno"}]
class NS:
    def recent(self, **k): return []
class P:
    def positions(self): return [{"symbol": "FUNO11.MX"}, {"symbol": "NAFTRAC.MX"}]

D = nd.NewsDigest(NS(), W(), P())
c = D.candidates()
titles = [x["item"].title for x in c]
assert not any("vieja" in t or "para comprar" in t for t in titles) and sum("Fed recorta" in t for t in titles) == 1, titles
assert any(x["geo"] for x in c) and c[0]["rank"] >= c[-1]["rank"]
idx = {x["item"].link: i for i, x in enumerate(c)}

# ---- sin IA
d0 = D.build()
assert "📰 Lo más relevante" in d0["text"] and "[Fibra Uno reporta" in d0["text"] and "🌍 Geopolítica" in d0["text"]
assert "(https://ap.com/aranceles)" in d0["text"]
print(d0["text"]); print()

# ---- con IA (y basura: índice fuera de rango, repetido, sin link inventado)
class Brain:
    def __init__(self): self.calls = []
    def is_ready(self): return True
    def complete_json(self, system, user, max_tokens=1500, fast=True):
        self.calls.append((system, user, fast))
        return {"titular": "La Fed recorta y el peso gana; tensión comercial EE.UU.-China",
                "noticias": [
                    {"i": idx["https://r.com/fed"], "titulo": "La Fed baja tasas 0.25 pp", "resumen": "Primer recorte del ciclo.",
                     "importa": "Abarata el crédito y favorece a las FIBRAs", "activos": ["S&P 500", "FUNO11"], "tono": "positivo"},
                    {"i": 999, "titulo": "inventada", "resumen": "x"},
                    {"i": idx["https://r.com/fed"], "titulo": "repetida"},
                    {"i": idx["https://ee.com/funo"], "titulo": "FUNO11 sube por ocupación", "resumen": "Mejor ocupación.",
                     "importa": "Es tu mayor posición después de DANHOS", "activos": ["FUNO11"], "tono": "positivo"},
                    {"i": idx["https://ap.com/aranceles"], "titulo": "Nuevos aranceles a China", "resumen": "Escala la tensión.",
                     "importa": "Riesgo para exportadores", "tono": "negativo"}],
                "geopolitica": "EE.UU. endurece aranceles a China mientras Rusia y Ucrania pactan una tregua.",
                "geo_refs": [idx["https://ap.com/aranceles"], idx["https://bbc.com/ucrania"], 999],
                "manana": "Dato de empleo en EE.UU."}
b = Brain(); D.brain = b
d = D.build(); t = d["text"]; print(t)
assert d["ai"] and b.calls[0][2] is False and "FUNO11.MX" in b.calls[0][1]
assert "1. 🟢 [La Fed baja tasas 0.25 pp](https://r.com/fed)" in t and "inventada" not in t and "repetida" not in t
assert "3. 🔴 [Nuevos aranceles a China](https://ap.com/aranceles)" in t
assert "Para leer más: [AP](https://ap.com/aranceles) · [BBC](https://bbc.com/ucrania)" in t
assert "🔭 Mañana: Dato de empleo" in t and "**La Fed recorta" in t
html_t = tg.to_html(t); assert '<a href="https://r.com/fed">' in html_t and "<b>La Fed recorta" in html_t
# IA falla -> sin IA
b2 = Brain(); b2.complete_json = lambda *a, **k: None; D.brain = b2
assert "Lo más relevante" in D.build()["text"]
print("digest ok")

# ---- avisos en tiempo real
from config import settings
got = []
svc = mn.MarketNewsService.__new__(mn.MarketNewsService)
svc._on_alert = lambda items: got.append(items); from collections import deque; svc._alert_times = deque()
def news(imp, hits=()):
    n = NewsItem(title=f"n{imp}", published=now); n.impact = imp; n.watch_hits = list(hits); return n
settings.NEWS_REALTIME = "urgentes"; svc._maybe_alert([news(4), news(4, ["FUNO11.MX"])])
assert not got
svc._maybe_alert([news(5)]); assert len(got) == 1
settings.NEWS_REALTIME = "no"; svc._alert_times.clear(); svc._maybe_alert([news(5)]); assert len(got) == 1
settings.NEWS_REALTIME = "todas"; svc._alert_times.clear(); svc._maybe_alert([news(4)]); assert len(got) == 2
settings.NEWS_REALTIME = "urgentes"
print("tiempo real ok")

# ---- bot: /noticias y el trabajo de las 21:30
from services import telegram_bot as tgm
def fake_call(self, method, http_timeout=30, **params):
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
srv = server.Server(); core = srv.core
core.digest = nd.NewsDigest(NS(), W(), P(), brain=Brain())
assert any(j["name"] == "news_digest" and j["hhmm"] == (21, 30) for j in core.jobs._jobs)
sent = []; core.n.notify = lambda text, **k: sent.append((text, k)); core.n.message = lambda t: sent.append((t, {}))
core._job_digest()
assert sent and sent[0][0].startswith("🌙 Resumen del día") and sent[0][1].get("kind") == "digest"
r = srv.on_text(111, "/noticias")
assert r.startswith("🌙") and "/noticias nuevo" in r
assert core.tools()["get_news_digest"]().startswith("🌙")
r2 = srv.on_text(111, "/noticias nuevo"); assert r2.startswith("🌙") and any("Armando" in s[0] for s in sent)
assert "📰 Noticias que pueden mover" in srv.on_text(111, "/mercado")
assert any(c == "noticias" for c, _ in server.TG_COMMANDS)
print("\nDIGEST OK"); os._exit(0)
