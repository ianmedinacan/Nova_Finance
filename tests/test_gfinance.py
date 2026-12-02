import os, sys, time, json, csv, io
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
exec(open("test_v8.py").read().split("# ---------------- motor completo")[0])
from services import gfinance as gf, market_data as md
import requests

# ---- números y fechas
for txt, val in (("29.90", 29.9), ("29,90", 29.9), ("1,234.50", 1234.5), ("1.234,50", 1234.5), ("MX$29.90", 29.9),
                 ("1,234", 1234), ("-0.23%", -0.23), ("#N/A", None), ("", None), ("Cargando...", None)):
    assert gf.parse_number(txt) == val, (txt, gf.parse_number(txt))
assert gf.parse_when("2026-12-01 14:59:58").hour == 14
assert gf.google_symbol("FUNO11.MX") == "BMV:FUNO11" and gf.google_symbol("^MXX") == "INDEXBMV:ME"

# ---- plantilla: se puede leer como CSV y trae fórmulas
tpl = gf.template_csv(["FUNO11.MX", "DANHOS13.MX"])
rows = list(csv.reader(io.StringIO(tpl)))
assert rows[0] == gf.HEADER and rows[1][1] == "BMV:FUNO11" and rows[1][2] == "=GOOGLEFINANCE($B2,C$1)"
assert rows[2][3] == "=GOOGLEFINANCE($B3,D$1)" and not any('"' in c for r in rows for c in r)
assert gf.google_symbol("NAFTRAC.MX") == "BMV:NAFTRACISHRS"
print(tpl)

# ---- links
assert gf.normalize_url("https://docs.google.com/spreadsheets/d/e/2PACX-abc/pubhtml").endswith("pub?output=csv")
assert gf.normalize_url("https://docs.google.com/spreadsheets/d/e/2PACX-abc/pub?gid=0&single=true&output=csv").count("output=csv") == 1
for bad in ("https://evil.com/x.csv", "http://169.254.169.254/", "https://docs.google.com/spreadsheets/d/abc/edit#gid=0"):
    try:
        gf.normalize_url(bad); raise SystemExit("aceptó " + bad)
    except gf.SheetError as e:
        print("✓ rechazado:", bad[:40], "→", str(e)[:60])

# ---- hoja publicada (lo que devuelve Google)
PUB = ("yahoo,google,price,closeyest,changepct,tradetime,currency\r\n"
       "WALMEX.MX,BMV:WALMEX,55.1,54.2,1.66,2026-12-01 14:59:58,MXN\r\n"
       "NUEVA.MX,BMV:NUEVA,#N/A,#N/A,#N/A,#N/A,#N/A\r\n"
       "DANHOS13.MX,BMV:DANHOS13,29.47,#ERROR!,#ERROR!,#ERROR!,#ERROR!\r\n")
data = gf.parse_sheet(PUB)
assert data["WALMEX.MX"]["price"] == 55.1 and data["WALMEX.MX"]["prev_close"] == 54.2
assert data["NUEVA.MX"]["price"] is None and data["NUEVA.MX"]["error"] == "#N/A"
d = data["DANHOS13.MX"]
assert d["price"] == 29.47 and d["prev_close"] is None and d["currency"] == "MXN" and d["change_pct"] is None
# hoja nueva de 5 columnas (sin tradetime ni currency)
d5 = gf.parse_sheet("yahoo,google,price,closeyest,changepct\nFUNO11.MX,BMV:FUNO11,36.53,36.1,1.19\n")["FUNO11.MX"]
assert d5["currency"] == "MXN" and d5["prev_close"] == 36.1 and d5["when"] is None
try:
    gf.parse_sheet("<!DOCTYPE html><html>Iniciar sesión</html>"); raise SystemExit("no falló")
except gf.SheetError as e:
    assert "Publicar en la web" in str(e)

class Resp:
    def __init__(self, text, code=200): self.text, self.status_code, self.encoding = text, code, None
calls = []
def fake_get(url, timeout=None, headers=None, **k):
    calls.append(url); return Resp(PUB)
requests.get = fake_get
gf._STATE = tmp / "gf.json"

# ---- MarketData real con Yahoo falso: .MX usa Google, AAPL sigue con Yahoo
real = md.MarketData()
real.history = lambda s, r="1mo", ttl=60: m.history(s, r, ttl)
sheet = gf.GoogleFinanceSheet()
assert not sheet.available
sheet.set_url("https://docs.google.com/spreadsheets/d/e/2PACX-abc/pubhtml")
assert json.loads((tmp / "gf.json").read_text())["url"].endswith("output=csv")
real.alt = sheet
q = real.quote("WALMEX.MX")
assert q["price"] == 55.1 and q["prev_close"] == 54.2 and abs(q["change_pct"] - 1.66) < 1e-9
assert q["source"] == "Google Finance" and q["yahoo_price"] != 55.1
q2 = real.quote("NUEVA.MX"); assert "source" not in q2           # #N/A en la hoja -> Yahoo
q3 = real.quote("AAPL"); assert "source" not in q3
n = len(calls); real.quote("WALMEX.MX"); assert len(calls) == n    # caché de 2 min
# Yahoo caído -> Google
real.history = lambda *a, **k: (_ for _ in ()).throw(md.MarketDataError("sin conexión"))
assert real.quote("WALMEX.MX")["price"] == 55.1
print("cotización ok")

# ---- comando en el bot
from services import telegram_bot as tgm
def fake_call(self, method, http_timeout=30, **params):
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
from core import bot_core
srv = server.Server(); core = srv.core
core.market = md.MarketData(); core.market.history = lambda s, r="1mo", ttl=60: m.history(s, r, ttl)
core.gfinance = gf.GoogleFinanceSheet(); core.gfinance.disable(); core.market.alt = core.gfinance
core.portfolio = P; core.fx = pf.FX(core.market)
docs = []
core.n.document = lambda path, caption="": docs.append(path)
r = core.command("/hojaprecios", origin="api")
assert "sheets.new" in r and docs and "WALMEX" in open(docs[-1]).read(), r
print(r[:300])
r = core.command("/hojaprecios https://docs.google.com/spreadsheets/d/abc/edit", origin="api"); assert r.startswith("✗")
r = core.command("/hojaprecios https://docs.google.com/spreadsheets/d/e/2PACX-abc/pub?output=csv", origin="api")
print(r); assert "Hoja conectada: 2" in r and "NUEVA.MX (#N/A)" in r
r = core.command("/hojaprecios", origin="api"); print(r)
assert "WALMEX" in r and "55.10" in r
r = core.command("/cotizar WALMEX.MX AAPL", origin="api"); print(r); assert "ᴳ" in r
val = pf.valuate(P, core.market, core.fx)
w = [x for a in val["accounts"].values() for x in a["rows"] if x["symbol"] == "WALMEX.MX"][0]
assert w["price"] == 55.1
d = core.diagnostics(); assert "Google Finance (hoja): 2 precio" in d, d
assert core.command("/hojaprecios quitar", origin="api").startswith("✓") and not core.gfinance.available
print("\nGFINANCE OK")
os._exit(0)
