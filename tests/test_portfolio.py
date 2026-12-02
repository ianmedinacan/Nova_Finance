import os
import sys
import tempfile
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC",
                   "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off", "EMAIL_ENABLED": "false"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from services import market_data as md  # noqa: E402
from services import portfolio as pf  # noqa: E402
from services import statement_parser as sp  # noqa: E402
import test_logic as T  # noqa: E402

TODAY = date(2026, 12, 4)   # viernes

# Precios fijos: AAPL 200 USD (ayer 198), VOO 500 USD, WALMEX 60 MXN, dólar 18
PRICES = {"AAPL": (200.0, 198.0, "USD"), "VOO": (500.0, 495.0, "USD"), "WALMEX.MX": (60.0, 61.0, "MXN"),
          "MXN=X": (18.0, 18.0, "MXN")}


class Market:
    def quote(self, s):
        if s not in PRICES:
            raise md.MarketDataError("no")
        p, prev, cur = PRICES[s]
        return {"symbol": s, "name": s + " Inc", "price": p, "prev_close": prev,
                "change_pct": (p / prev - 1) * 100, "currency": cur, "last_date": TODAY, "market_time": None}

    def history(self, s, range_="1mo", ttl=60):
        if s not in PRICES:
            raise md.MarketDataError("no")
        p, prev, cur = PRICES[s]
        start = md.monday_of(TODAY) - timedelta(days=7)
        closes = [p * 0.9] * 5 + [p * 0.95, p * 0.97, p * 0.98, prev, p]   # vie anterior = 0.9p
        h = md.parse_yahoo_chart(T.make_chart(s, start, closes, name=s), s)
        h.currency = cur
        h.price = p
        return h

    def resolve(self, s):
        s = s.upper()
        if s in PRICES:
            return s, s + " Inc"
        if s + ".MX" in PRICES:
            return s + ".MX", "Walmart de México"
        return None


tmp = Path(tempfile.mkdtemp())
P = pf.Portfolio(path=tmp / "pf.json")
fx = pf.FX(Market())

# GBM en pesos: AAPL por SIC comprado a 3,000 MXN; WALMEX a 55
P.replace_account("GBM", "MXN", [
    {"symbol": "AAPL", "qty": 2, "avg_cost": 3000, "cost_currency": "MXN"},
    {"symbol": "WALMEX.MX", "qty": 100, "avg_cost": 55, "cost_currency": "MXN"}], as_of="2026-11-30", cash=1500)
# Cuenta en dólares: VOO comprado a 450 USD
P.replace_account("Revolut", "USD", [{"symbol": "VOO", "qty": 2, "avg_cost": 450, "cost_currency": "USD"}])

v = pf.valuate(P, Market(), fx)
g, r = v["accounts"]["GBM"], v["accounts"]["Revolut"]
# AAPL en GBM: 2*200*18 = 7,200 MXN; costo 6,000. WALMEX: 6,000 vs 5,500
assert abs(g["value"] - 13200) < 1e-6 and abs(g["cost"] - 11500) < 1e-6, g
assert r["currency"] == "USD" and abs(r["value"] - 1000) < 1e-6 and abs(r["pnl"] - 100) < 1e-6, r
# Total: (13,200 + 1,500 efectivo) + 1000*18 = 32,700 MXN
assert abs(v["total"]["mxn"] - 32700) < 1e-6, v["total"]
print(pf.portfolio_text(v, P))

chg = pf.change_since(P, Market(), fx, md.monday_of(TODAY))
assert chg["accounts"]["Revolut"]["currency"] == "USD"
assert abs(chg["accounts"]["Revolut"]["pct"] - (1 / 0.9 - 1) * 100) < 0.01, chg["accounts"]["Revolut"]
print(pf.weekly_text(chg, "esta semana"))

# Manual
acct = P.upsert("VOO", 1, 470, "USD")
assert acct == "Manual USD" and P.account_currency("Manual USD") == "USD"
assert P.remove("VOO") == 2
assert P.remove_account("revolut") is True
print("portfolio ok")

# ---------- lector de estado de cuenta (Claude simulado)
GBM_JSON = {"accounts": [
    {"broker": "GBM", "account_label": "GBM pesos", "account_currency": "MXN", "as_of": "2026-11-30", "cash": "1500.5",
     "positions": [{"yahoo_symbol": "AAPL", "name": "Apple", "qty": 2, "avg_cost": 3000, "cost_currency": "MXN"},
                   {"yahoo_symbol": "WALMEX", "name": "Walmart de México", "qty": "100", "avg_cost": 55},
                   {"yahoo_symbol": "", "qty": 3}],
     "other_holdings": [{"name": "CETES 28", "value": 5000}]},
    {"broker": "GBM", "account_label": "GBM dólares", "account_currency": "USD", "as_of": "2026-11-30",
     "positions": [{"yahoo_symbol": "VOO", "name": "Vanguard S&P 500", "qty": 1.5, "avg_cost": 460, "cost_currency": "USD"}]}],
    "notes": ""}


class Brain:
    calls = []

    def is_ready(self):
        return True

    def complete_json_blocks(self, system, blocks, max_tokens=4000):
        self.calls.append(blocks)
        return GBM_JSON


blocks = sp.build_blocks(b"%PDF-1.4 fake", "estado.pdf", "application/pdf")
assert blocks[0]["type"] == "document" and blocks[0]["source"]["media_type"] == "application/pdf"
blocks = sp.build_blocks(b"\xff\xd8jpeg", "foto.jpg", "image/jpeg")
assert blocks[0]["type"] == "image"
blocks = sp.build_blocks("Emisora,Títulos\nAAPL *,2\n".encode(), "pos.csv")
assert "AAPL *" in blocks[0]["text"]
try:
    sp.build_blocks(b"x", "a.docx")
    raise AssertionError
except sp.StatementError:
    pass

# PDF con contraseña real
from pypdf import PdfWriter  # noqa: E402
import io  # noqa: E402
w = PdfWriter()
w.add_blank_page(100, 100)
w.encrypt("RFC123")
buf = io.BytesIO()
w.write(buf)
enc = buf.getvalue()
for pw, expect in ((None, "PASSWORD"), ("mala", "BADPASSWORD")):
    try:
        sp.build_blocks(enc, "e.pdf", password=pw)
        raise AssertionError
    except sp.StatementError as e:
        assert str(e) == expect, e
ok = sp.build_blocks(enc, "e.pdf", password="RFC123")
assert ok[0]["type"] == "document"
print("pdf con contraseña ok")

# ---------- servidor: archivo -> confirmación -> guardar
calls = []
from services import telegram_bot as tgm  # noqa: E402


def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates":
        time.sleep(0.2)
        return []
    if method == "getFile":
        return {"file_path": "documents/file_1.pdf"}
    return {"ok": True}


tgm.TelegramBot._call = fake_call
import server  # noqa: E402

srv = server.Server()
core = srv.core
core.portfolio = pf.Portfolio(path=tmp / "pf2.json")
core.market = Market()
core.fx = pf.FX(core.market)
core.mood._portfolio, core.mood._market, core.mood._fx = core.portfolio, core.market, core.fx
core.watchlist = __import__("services.watchlist", fromlist=["Watchlist"]).Watchlist(path=tmp / "wl.json", seed=[])
core.brain = Brain()

reply = srv.on_file(111, b"%PDF-1.4 fake", "estado.pdf", "application/pdf", "")
text, buttons = reply
print(text)
assert "GBM pesos" in text and "GBM dólares" in text and "WALMEX.MX" in text and "CETES" in text
pid = buttons[0][0][1].split(":")[2]
assert srv.on_callback(111, f"pf:no:{pid}").startswith("Cancelado")
assert not core.portfolio.has_positions()

text, buttons = srv.on_file(111, b"%PDF-1.4 fake", "estado.pdf", "application/pdf", "clave: ABC")
pid = buttons[0][0][1].split(":")[2]
saved = []
srv.tg.send = lambda t, chat_id=None, **k: saved.append(t)
assert srv.on_callback(111, f"pf:ok:{pid}") == "Guardando…"
for _ in range(50):
    if saved:
        break
    time.sleep(0.1)
assert saved and "Guardado" in saved[0], saved
print(saved[0])
accts = core.portfolio.accounts()
assert accts["GBM pesos"]["currency"] == "MXN" and accts["GBM dólares"]["currency"] == "USD"
assert set(core.watchlist.symbols()) == {"AAPL", "WALMEX.MX", "VOO"}
assert srv.on_callback(111, f"pf:ok:{pid}").startswith("Ese estado")   # no se guarda dos veces

# Ánimo ponderado
st = core.mood.refresh()
assert st["weighted"] and st["n"] == 3, st
print("ánimo ponderado:", round(st["avg"], 3))

# Comandos
print(core.command("/cuentas"))
print(core.command("/posicion VOO 1 470 USD"))
assert "Manual USD" in core.command("/cuentas")

# ---------- Telegram: documento llega al worker y se descarga
srv2_calls = []
bot = srv.tg
bot.send = tgm.TelegramBot.send.__get__(bot)
bot._s = types.SimpleNamespace(get=lambda url, timeout=60: types.SimpleNamespace(content=b"PDFDATA", raise_for_status=lambda: None),
                               post=None)
got = []
bot.on_file = lambda cid, data, name, mime, cap: (got.append((data, name, cap)), "ok")[1]
bot.start()
bot._handle_update({"update_id": 5, "message": {"chat": {"id": 111}, "caption": "clave X",
                    "document": {"file_id": "F1", "file_name": "gbm.pdf", "mime_type": "application/pdf", "file_size": 1000}}})
time.sleep(0.6)
assert got == [(b"PDFDATA", "gbm.pdf", "clave X")], got
bot._handle_update({"update_id": 6, "message": {"chat": {"id": 111}, "photo": [{"file_id": "s"}, {"file_id": "BIG"}]}})
time.sleep(0.6)
assert got[-1][1] == "foto.jpg"
bot.stop()
print("telegram archivos ok")

# ---------- reporte semanal con portafolio
import services.weekly_report as W  # noqa: E402
W._STATE_PATH = tmp / "st.json"
from config import settings  # noqa: E402
settings.REPORTS_DIR = tmp


class News:
    def recent(self, **k):
        return []

    def ticker_headlines(self, *a, **k):
        return []

    def scan(self, **k):
        return []


rep = W.WeeklyReporter(core.watchlist, core.market, News(), brain=None)
rep.portfolio_section = core._portfolio_section
r = rep.build("viernes", datetime(2026, 12, 4, 16, 5))
assert "💼 Tu portafolio esta semana" in r.text and "Tu portafolio esta semana" in r.html, r.text
print(r.text[:900])
print("\nPORTFOLIO OK")
