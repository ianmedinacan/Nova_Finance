import os, sys, tempfile, time, json
from datetime import date, timedelta
from pathlib import Path

os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111",
                   "QUIET_HOURS": "off", "RISK_MC_SIMS": "50000"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
import numpy as np
from services import market_data as md, portfolio as pf, risk_engine as RE, banxico as bx

TODAY = date.today()
tmp = Path(tempfile.mkdtemp())

# ---------------- mercado falso: 10 años, rendimientos correlacionados con colas y una caída tipo COVID
SPEC = {"^GSPC": ("USD", 0.0004, 0.011), "AAPL": ("USD", 0.0007, 0.018), "NVDA": ("USD", 0.0012, 0.030),
        "VOO": ("USD", 0.0004, 0.011), "WALMEX.MX": ("MXN", 0.0001, 0.015), "^MXX": ("MXN", 0.0002, 0.010),
        "MXN=X": ("MXN", 0.00005, 0.006), "NUEVA.MX": ("MXN", 0.0003, 0.02)}
P0 = {"^GSPC": 2000, "AAPL": 25, "NVDA": 5, "VOO": 190, "WALMEX.MX": 45, "^MXX": 43000, "MXN=X": 18, "NUEVA.MX": 10}
DAYS = [d for d in (date(2015, 1, 2) + timedelta(days=i) for i in range((TODAY - date(2015, 1, 2)).days + 1))
        if d.weekday() < 5]
rng = np.random.default_rng(1)
mkt = rng.standard_t(4, len(DAYS)) / np.sqrt(2)
crash = np.array([date(2020, 2, 20) <= d <= date(2020, 3, 23) for d in DAYS])
SER = {}
for s, (cur, mu, sig) in SPEC.items():
    b = {"^GSPC": 1, "VOO": 1, "AAPL": 1.1, "NVDA": 1.6, "WALMEX.MX": 0.5, "^MXX": 0.6, "MXN=X": -0.3, "NUEVA.MX": 0.7}[s]
    idio = rng.standard_t(4, len(DAYS)) / np.sqrt(2)
    r = mu + sig * (b * mkt * 0.7 + idio * np.sqrt(max(1 - (0.7 * b) ** 2, 0.1)) * 0.7)
    r = np.where(crash, r - 0.012 * b, r)
    SER[s] = P0[s] * np.cumprod(1 + r)


class Market:
    def __init__(self):
        self.calls = 0

    def history(self, s, range_="1mo", ttl=60):
        self.calls += 1
        if s not in SER:
            raise md.MarketDataError("no encontrado")
        days, closes = DAYS, SER[s]
        if s == "NUEVA.MX":                       # cotiza desde hace 60 días
            days, closes = DAYS[-60:], closes[-60:]
        bars = [md.Bar(d, c, c, c, c) for d, c in zip(days, closes)]
        return md.History(s, s, SPEC[s][0], bars, bars[-1].c, None)

    def quote(self, s):
        h = self.history(s)
        return {"symbol": s, "name": s, "price": h.bars[-1].c, "prev_close": h.bars[-2].c,
                "change_pct": (h.bars[-1].c / h.bars[-2].c - 1) * 100, "currency": h.currency,
                "last_date": h.bars[-1].d, "market_time": None}


class FakeBanxico:
    available = True

    def cetes28(self):
        return 7.15

    def inflation(self):
        return {"annual": 3.8, "month": date(TODAY.year, TODAY.month, 1) - timedelta(days=20), "inpc": []}


m = Market()
fx = pf.FX(m)
P = pf.Portfolio(path=tmp / "pf.json")
P.replace_account("GBM", "MXN", [{"symbol": "AAPL", "qty": 20, "avg_cost": 2500, "cost_currency": "MXN"},
                                 {"symbol": "WALMEX.MX", "qty": 300, "avg_cost": 55},
                                 {"symbol": "NUEVA.MX", "qty": 100, "avg_cost": 10},
                                 {"symbol": "NOEXISTE", "qty": 1, "avg_cost": 1}], cash=3000)
P.replace_account("Revolut", "USD", [{"symbol": "VOO", "qty": 4, "avg_cost": 420, "cost_currency": "USD"},
                                     {"symbol": "NVDA", "qty": 15, "avg_cost": 100, "cost_currency": "USD"}])
P.add_fixed("Cajita Nu", 40000, 9.0)

# ---------------- motor completo
eng = RE.RiskEngine(P, m, fx, FakeBanxico())
import tracemalloc
tracemalloc.start()
t0 = time.time()
r = eng.compute()
secs = time.time() - t0
peak = tracemalloc.get_traced_memory()[1] / 1e6
print(f"compute: {secs:.2f}s  pico memoria python {peak:.0f} MB  T={r['T']} n={r['n']}")
txt = RE.risk_report_text(r)
print(txt)
assert 0 <= r["score"]["score"] <= 100
assert r["rf_source"].startswith("CETES") and abs(r["rf"] - 0.0715) < 1e-9
assert 0.4 < r["beta"] < 1.5, r["beta"]
assert r["var"]["95_21"]["hist"][1] >= r["var"]["95_21"]["hist"][0] > r["var"]["95_1"]["hist"][0] > 0
assert r["var"]["99_1"]["mc"][0] > r["var"]["95_1"]["mc"][0]
assert abs(sum(r["weights"].values()) - 1) < 1e-9
mk = r["markowitz"]
assert mk and abs(sum(mk["w_maxsharpe"]) - 1) < 1e-6 and max(mk["w_maxsharpe"]) <= mk["cap"] + 1e-6
assert mk["sharpe_max"] >= mk["sharpe_current"] - 1e-6
assert mk["minvar"][0] <= mk["current"][0] + 1e-9
assert r["min_cvar"]["cvar_min"] <= r["min_cvar"]["cvar_current"] + 1e-9
assert abs(sum(c["risk"] for c in r["contrib"]) - r["weights"]["equity"] * 0 - 1) < 1e-6
assert any("NUEVA.MX" in n for n in r["notes"]) and any("NOEXISTE" in n for n in r["notes"])
covid = [s for s in r["stress"] if s["name"].startswith("COVID")][0]
assert covid["ret"] < -0.05 and "NUEVA.MX" in covid["proxied"], covid
assert r["real"] and 0 < r["real"]["p_beat"] < 1
json.dumps(r, default=str)                                 # se puede guardar en caché
print("motor ok")

# ---------------- sin Banxico: usa la tasa de la renta fija
r2 = RE.RiskEngine(P, m, fx, None).compute()
assert abs(r2["rf"] - 0.09) < 1e-9 and r2["real"] is None and any("BANXICO_TOKEN" in n for n in r2["notes"])
print("sin banxico ok")

# ---------------- solo una acción + renta fija (sin Markowitz)
P1 = pf.Portfolio(path=tmp / "pf1.json")
P1.replace_account("GBM", "MXN", [{"symbol": "VOO", "qty": 2, "avg_cost": 400, "cost_currency": "USD"}])
P1.add_fixed("Cetes", 50000, 7.0)
r3 = RE.RiskEngine(P1, m, fx, FakeBanxico()).compute()
assert r3["markowitz"] is None and r3["score"]["score"] < r["score"]["score"], (r3["score"], r["score"])
print("una acción ok", r3["score"]["score"], "vs", r["score"]["score"])

# ---------------- score: extremos
lo = RE.risk_score({"vol": 0.01, "cvar": 0.005, "conc": 0.05, "beta": 0.05, "te": 0.01, "regime": 0.6})
hi = RE.risk_score({"vol": 0.6, "cvar": 0.4, "conc": 0.9, "beta": 2, "te": 0.4, "regime": 2.5})
assert lo["score"] < 10 and hi["score"] > 95 and lo["label"] == "Muy conservador" and hi["label"] == "Muy agresivo"
print("score ok")

# ---------------- Banxico (parseo y caché)
class Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


bx._CACHE = tmp / "bx.json"
B = bx.Banxico("tok")
calls = []


def fake_get(url, headers=None, timeout=None, **k):
    calls.append(url)
    assert headers.get("Bmx-Token") == "tok"
    if "SF43936" in url:
        return Resp(200, {"bmx": {"series": [{"idSerie": "SF43936", "datos": [
            {"fecha": "20/11/2026", "dato": "7.20"}, {"fecha": "27/11/2026", "dato": "7.15"}]}]}})
    if "SP1" in url:
        datos = [{"fecha": f"01/{mm:02d}/{yy}", "dato": f"{130 * (1.003 ** k):,.3f}"}
                 for k, (yy, mm) in enumerate([(2025, x) for x in range(10, 13)] + [(2026, x) for x in range(1, 11)])]
        return Resp(200, {"bmx": {"series": [{"idSerie": "SP1", "datos": datos}]}})
    return Resp(401, {})


import requests
orig = requests.get
requests.get = fake_get
try:
    assert abs(B.cetes28() - 7.15) < 1e-9
    inf = B.inflation()
    assert abs(inf["annual"] - (1.003 ** 12 - 1) * 100) < 0.01, inf["annual"]
    n_calls = len(calls)
    B.cetes28()
    assert len(calls) == n_calls, "debió usar caché"
finally:
    requests.get = orig
print("banxico ok", round(inf["annual"], 2))
print("\nV8 OK")

# ---------------- tarjetas
from services import charts
import shutil
for fn, name, data in ((charts.risk_card, "v8_riesgo.png", r), (charts.frontier_card, "v8_frontera.png", r),
                       (charts.risk_card, "v8_riesgo_simple.png", r3)):
    t0 = time.time()
    o = fn(data, tmp / name)
    shutil.copy(o, str(tmp / ("copia_" + name)))
    print(name, f"{time.time() - t0:.2f}s")
print("TARJETAS OK")
