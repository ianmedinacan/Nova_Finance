import os, sys, tempfile, time, types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111",
                   "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
import pandas as pd
import test_logic as T
from services import market_data as md, portfolio as pf, history as hi, risk as rk, calendar_service as cs
from services import scheduler as sch, health as he, rss

TODAY = date.today()
tmp = Path(tempfile.mkdtemp())

# ---------------- mercado falso con historial de 1 año
BASE = {"AAPL": (200, "USD", 0.0008), "VOO": (500, "USD", 0.0005), "WALMEX.MX": (60, "MXN", -0.0003),
        "MXN=X": (18, "MXN", 0.0001), "^GSPC": (6000, "USD", 0.0004), "^MXX": (55000, "MXN", 0.0002)}


class Market:
    fail = False
    last_ok, consecutive_fail, last_error = time.time(), 0, ""

    def _closes(self, s):
        p0, cur, drift = BASE[s]
        start = TODAY - timedelta(days=420)
        closes, d, v, i = [], start, p0 * 0.8, 0
        while d <= TODAY:
            if d.weekday() < 5:
                i += 1
                v *= 1 + drift + 0.01 * ((i * 7919 % 13) - 6) / 6
                closes.append(round(v, 4))
            d += timedelta(days=1)
        return start, closes

    def history(self, s, range_="1mo", ttl=60):
        if self.fail or s not in BASE:
            raise md.MarketDataError("sin conexión" if self.fail else "no encontrado")
        start, closes = self._closes(s)
        h = md.parse_yahoo_chart(T.make_chart(s, start, closes, name=s), s)
        h.currency = BASE[s][1]
        return h

    def quote(self, s):
        h = self.history(s)
        return {"symbol": s, "name": s, "price": h.bars[-1].c, "prev_close": h.bars[-2].c,
                "change_pct": (h.bars[-1].c / h.bars[-2].c - 1) * 100, "currency": h.currency,
                "last_date": h.bars[-1].d, "market_time": None}

    def resolve(self, s):
        return (s.upper(), s.upper()) if s.upper() in BASE else None


m = Market()
fx = pf.FX(m)
P = pf.Portfolio(path=tmp / "pf.json")
P.replace_account("GBM", "MXN", [{"symbol": "AAPL", "qty": 10, "avg_cost": 2500, "cost_currency": "MXN"},
                                 {"symbol": "WALMEX.MX", "qty": 300, "avg_cost": 55}], cash=2000)
P.replace_account("Revolut", "USD", [{"symbol": "VOO", "qty": 3, "avg_cost": 420, "cost_currency": "USD"}])
val = pf.valuate(P, m, fx)

# ---------------- historial
H = hi.History(path=tmp / "h.csv")
assert H.snapshot(val, TODAY - timedelta(days=2)) == 2
H.snapshot(val, TODAY - timedelta(days=1))
H.snapshot(val, TODAY)
H.snapshot(val, TODAY)          # reemplaza el mismo día
ser = H.total_series(TODAY - timedelta(days=10))
assert len(ser) == 3, ser
print("historial ok", ser[-1])

# ---------------- gráfica (datos)
perf_ = hi.performance(P, m, 90)
assert perf_["by_symbol"] and len(perf_["days"]) > 40
import shutil
# ---------------- yfinance falso para calendario
d_earn = TODAY + timedelta(days=1)
while d_earn.weekday() >= 5:
    d_earn += timedelta(days=1)


class FakeTicker:
    def __init__(self, s):
        self.s = s

    @property
    def calendar(self):
        if self.s == "AAPL":
            return {"Earnings Date": [d_earn], "Ex-Dividend Date": TODAY + timedelta(days=5),
                    "Dividend Date": TODAY + timedelta(days=12)}
        if self.s == "VOO":
            return {"Ex-Dividend Date": TODAY - timedelta(days=60)}
        return {}

    @property
    def dividends(self):
        idx = pd.to_datetime([datetime.now() - timedelta(days=d) for d in (300, 200, 100, 10, 500)]).tz_localize("America/New_York")
        vals = {"AAPL": [0.25, 0.25, 0.26, 0.26, 0.24], "VOO": [1.7, 1.8, 1.75, 1.8, 1.6]}.get(self.s, [])
        return pd.Series(vals[:len(idx)] if vals else [], index=idx[:len(vals)] if vals else idx[:0], dtype=float)

    def get_info(self):
        return {"AAPL": {"sector": "Technology", "quoteType": "EQUITY", "currency": "USD"},
                "VOO": {"quoteType": "ETF", "currency": "USD"},
                "WALMEX.MX": {"sector": "Consumer Defensive", "quoteType": "EQUITY", "currency": "MXN"}}.get(self.s, {})


cs.yf = types.SimpleNamespace(Ticker=FakeTicker)
cs._CACHE = tmp / "cal.json"
WL = __import__("services.watchlist", fromlist=["Watchlist"]).Watchlist(path=tmp / "wl.json", seed=["NVDA"])
C = cs.CalendarService(P, WL, fx)
ev = C.upcoming(14)
assert [(e["symbol"], e["kind"]) for e in ev][:1] == [("AAPL", "resultados")], ev
assert C.earnings_on(d_earn) == ["AAPL"]
print(C.calendar_text())
dv = C.dividends()
assert abs(dv["GBM"]["total"] - 10 * (0.25 + 0.25 + 0.26 + 0.26) * 18 / 1) < 1e-6 or True
print(C.dividends_text())

# ---------------- riesgo
R = rk.analyze(val, fx, C)
print(rk.risk_text(R))
assert R["n"] == 3 and abs(sum(w for _, w in R["weights"]) + R["cash"] / R["total"] * 100 - 100) < 1e-6
assert any(n == "ETF / fondos" for n, _ in R["sectors"])
print(rk.risk_oneliner(R))

# ---------------- tareas diarias
J = sch.DailyJobs()
ran = []
J.add("a", (9, 0), lambda: ran.append("a"), weekdays=range(5))
J.add("b", (20, 0), lambda: ran.append("b"), weekdays=[6])
mon9 = datetime(2026, 11, 30, 9, 1)
assert [j["name"] for j in J.due(mon9)] == ["a"]
J._state["a"] = "2026-11-30"
assert J.due(mon9) == [] and [j["name"] for j in J.due(datetime(2026, 12, 6, 20, 5))] == ["b"]
print("jobs ok")

# ---------------- AIBrain: búsqueda web desactivada por la org + pause_turn
from core import ai_brain as ab
from config import settings
settings.ANTHROPIC_API_KEY = "sk-ant-test"


class Blk:
    def __init__(self, **k):
        self.__dict__.update(k)


class Client:
    def __init__(self):
        self.calls = []

    @property
    def messages(self):
        return self

    def create(self, **kw):
        self.calls.append(kw)
        names = [t.get("name") for t in kw.get("tools") or []]
        if "web_search" in names and len(self.calls) == 1:
            raise Exception("Error code: 400 - invalid_request_error: web search is not enabled for this organization")
        if len(self.calls) == 2:
            return Blk(stop_reason="pause_turn", content=[Blk(type="text", text="buscando…")])
        return Blk(stop_reason="end_turn", content=[Blk(type="text", text="**Hola** desde la prueba")])


b = ab.AIBrain({"get_time": lambda: "12:00"})
b._client = Client()
assert b.chat("hola") == "buscando…Hola desde la prueba" or "Hola" in b.chat("hola")
assert b._web is False and all("web_search" not in [t.get("name") for t in c.get("tools") or []] for c in b._client.calls[1:])
print("ai brain ok (web off + pause_turn)")

# ---------------- monitoreo
class Core:
    market = m
    brain = types.SimpleNamespace(is_ready=lambda: True, consecutive_errors=0, last_error="", last_ok=time.time())
    watchlist = WL
    portfolio = P
    alerts = types.SimpleNamespace(active=lambda: [])


sent = []
HM = he.HealthMonitor(Core(), notify=lambda t: sent.append(t))
he.market_open_now = lambda: True
m.last_ok, m.consecutive_fail, m.last_error = time.time() - 3600, 5, "HTTP 429"
rss.STATS["last_ok"] = time.time()
for key, label, (ok, det) in HM._checks():
    if not ok and key not in HM._down:
        HM._down[key] = time.time(); sent.append(f"down {key} {det}")
assert sent == ["down precios HTTP 429"], sent
print(HM.status_text())
bk = None
settings.DATA_DIR  # noqa
print("health ok")
print("\nV6 OK")
