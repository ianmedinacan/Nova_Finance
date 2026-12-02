import os, sys, time, types
from datetime import date, timedelta
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
exec(open("test_v6.py").read().split("# ---------------- riesgo")[0])   # mercado/portafolio/yfinance falsos
from services import portfolio as pf, risk as rk, charts
from config import settings

# ---------- renta fija
f = {"name": "CETES 28", "amount": 100000, "rate": 10.0, "maturity": (date.today() + timedelta(days=10)).isoformat(),
     "as_of": (date.today() - timedelta(days=73)).isoformat()}
assert abs(pf.fixed_value(f) - 100000 * (1 + 0.10 * 73 / 365)) < 1e-6
f2 = dict(f, maturity=(date.today() - timedelta(days=30)).isoformat())
assert abs(pf.fixed_value(f2) - 100000 * (1 + 0.10 * 43 / 365)) < 1e-6      # deja de crecer al vencer
P.replace_account("CETESdirecto", "MXN", [], as_of=(date.today() - timedelta(days=20)).isoformat(),
                  fixed_income=[{"name": "CETES 91 días", "type": "CETES", "amount": 40000, "rate": 10.5,
                                 "maturity": "2027-02-20"},
                                {"name": "Bondes F", "type": "bono", "amount": "15,000", "rate": "9.8%"}])
acct = P.add_fixed("Cajita Nu", 25000, 9.0)
assert acct == "Renta fija MXN"
val = pf.valuate(P, m, fx)
t = val["total"]
assert t["fixed_mxn"] > 80000 and abs(t["mxn"] - (t["equity_mxn"] + t["fixed_mxn"] + t["cash_mxn"])) < 1e-6, t
txt = pf.portfolio_text(val, P); print(txt[-900:])
assert "CETES 91 días" in txt and "Renta fija" in txt
print("renta fija ok")

# ---------- análisis y distribución
R = rk.analyze(val, fx, C)
names = [n for n, _ in R["sectors"]]
assert "Renta fija" in names and "Efectivo" in names and abs(sum(v for _, v in R["sectors"]) - R["total"]) < 1e-6
print(rk.distribution_text(R)); print(rk.risk_oneliner(R))
out = charts.distribution_card(R, tmp / "dist.png"); import shutil; shutil.copy(out, str(__import__("tempfile").gettempdir() + "/v7_distribucion.png"))
from services.history import performance
perf = performance(P, m, 90)
q = m.quote("MXN=X")
out = charts.performance_card(perf, t["mxn"], t["day_mxn"], t["day_pct"], q["price"], q["change_pct"], 90,
                              tmp / "perf.png", has_fixed=True)
shutil.copy(out, str(__import__("tempfile").gettempdir() + "/v7_grafica.png"))
out = charts.performance_card(performance(P, m, 30), t["mxn"], -1234, -0.8, 18.2, 0.4, 30, tmp / "p30.png")
shutil.copy(out, str(__import__("tempfile").gettempdir() + "/v7_grafica_1m.png"))
print("charts ok")

# ---------- validación de clave
for k, expect in (("apikey_0131HQkxyz", "ID de la clave"), ("sk-ant-oat01-abc" + "x" * 80, "token de sesión"),
                  ("\"sk-ant-api03-" + "x" * 90 + "\" ", ""), ("sk-ant-api03-corta", "incompleta"), ("hola", "formato")):
    os.environ["ANTHROPIC_API_KEY"] = k
    import importlib; importlib.reload(settings)
    prob = settings.api_key_problem()
    assert (expect in prob) if expect else prob == "", (k, prob)
print("clave ok")
os.environ["ANTHROPIC_AUTH_TOKEN"] = "malo"; os.environ["ANTHROPIC_API_KEY"] = "sk-ant-api03-" + "x" * 90
importlib.reload(settings)
from core import ai_brain as ab; importlib.reload(ab)
b = ab.AIBrain({})
assert "ANTHROPIC_AUTH_TOKEN" not in os.environ and b.is_ready()
b.consecutive_errors, b.last_error, b.first_error_ts = 1, "Error code: 401 - authentication_error Invalid bearer token", time.time()
assert b.auth_failed()
print("auth ok")
print("\nV7 OK")
