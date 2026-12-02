import os, sys, time, types, json
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
exec(open("test_v8.py").read().split("# ---------------- motor completo")[0])   # mercado, banxico y portafolio falsos
from services import calendar_service as cs, telegram_bot as tgm


class FakeTicker:
    def __init__(self, s):
        self.s = s
    calendar = {}
    dividends = None

    def get_info(self):
        return {"AAPL": {"sector": "Technology", "quoteType": "EQUITY"}, "NVDA": {"sector": "Technology"},
                "VOO": {"quoteType": "ETF"}, "WALMEX.MX": {"sector": "Consumer Defensive"}}.get(self.s, {})


cs.yf = types.SimpleNamespace(Ticker=FakeTicker)
cs._CACHE = tmp / "cal.json"
calls = []


def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates":
        time.sleep(0.2)
        return []
    return {"ok": True}


tgm.TelegramBot._call = fake_call
import server
from services.risk_engine import RiskEngine
srv = server.Server()
core = srv.core
core.market, core.fx, core.portfolio = m, fx, P
core.calendar = cs.CalendarService(P, core.watchlist, fx)
core.banxico = FakeBanxico()
core.risk_engine = RiskEngine(P, m, fx, core.banxico)
core._risk_cache_path = tmp / "risk_cache.json"

# /riesgo por Telegram -> tarjeta + nada más
calls.clear()
t0 = time.time()
assert srv.on_text(111, "/riesgo") is None
photo = [c for c in calls if c[0] == "sendPhoto"]
assert photo and "Score de riesgo" in photo[0][1]["caption"], calls
print("riesgo tg:", round(time.time() - t0, 2), "s |", photo[0][1]["caption"].splitlines()[0])
n_hist = m.calls
# segunda vez: usa caché del día (no recalcula)
assert core.command("/riesgo", origin="api").startswith("🧭")
assert m.calls - n_hist < 15, m.calls - n_hist
r = core.command("/riesgo detalle", origin="api")
assert "VaR 95% 1 mes" in r and "Concentración" in r or "pesa" in r, r[:300]
# /frontera
calls.clear()
assert srv.on_text(111, "/frontera") is None
assert calls and calls[0][0] == "sendPhoto", calls
print("frontera:", calls[0][1]["caption"][:120])
assert "Máximo Sharpe" in core.command("/frontera", origin="api")
calls.clear()
assert "envió" in core.command("/frontera enviar", origin="api") and calls[0][0] == "sendPhoto"
# herramientas de la IA
tools = core.tools()
assert {"get_risk", "send_risk_chart", "send_frontier_chart"} <= set(tools)
calls.clear()
out = tools["send_risk_chart"]()
assert "Score de riesgo" in out and "envió" in out and calls[0][0] == "sendPhoto"
from core import ai_brain
names = {t["name"] for t in ai_brain.TOOLS_SCHEMA}
assert {"send_risk_chart", "send_frontier_chart"} <= names
# trabajo diario: cambio de nivel -> aviso
cache = json.loads(core._risk_cache_path.read_text())
cache["last"]["score"] = {"score": 85.0, "label": "Muy agresivo", "parts": []}
cache["scores"] = {"2020-01-01": 70.0}
core._risk_cache_path.write_text(json.dumps(cache))
notes = []
core.n.notify = lambda text, **k: notes.append(text)
core._job_risk()
assert notes and "pasó de 85 (Muy agresivo)" in notes[0], notes
line = core.risk_week_line()
assert line.startswith("🧭 Score de riesgo:") and "vs hace una semana" in line, line
print("job:", notes[0].splitlines()[0]); print("viernes:", line)
# portafolio vacío
from services import portfolio as pf2
core.portfolio = pf2.Portfolio(path=tmp / "vacio.json")
assert "Primero carga" in core.command("/riesgo", origin="api")
assert "necesito acciones" in core.command("/frontera", origin="api")
# diagnóstico
d = core.diagnostics()
assert "Base de datos: nova.db" in d and "MotherDuck" in d, d
assert "MOTHERDUCK_TOKEN" in core.command("/sincronizar", origin="api")
assert "Banxico: CETES 28 = 7.15%" in d and "Motor de riesgo" in d, d
# menú de Telegram
assert any(b[1] == "rc:/frontera" for row in server.MENU["riesgo"][1] for b in row)
print("\nV8 SERVER OK")
srv.tg.stop() if hasattr(srv.tg, "stop") else None
os._exit(0)
