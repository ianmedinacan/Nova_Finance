import os, sys, tempfile, time, types
from datetime import date
from pathlib import Path
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111",
                   "QUIET_HOURS": "off", "EMAIL_ENABLED": "false"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from services import price_alerts as pa
from services.portfolio import FX
from services.market_data import MarketDataError

P = lambda *a: pa.parse_alert(list(a))
assert P("NVDA", "<", "150") == {"symbol": "NVDA", "kind": "price", "op": "<", "value": 150.0, "currency": None}
assert P("nvda", ">200")["op"] == ">"
assert P("NVDA", "150")["op"] == "auto"
assert P("NVDA", "baja", "a", "150")["op"] == "<"
assert P("NVDA", "sube", "1,200.50")["value"] == 1200.5
assert P("AAPL", "<", "3500", "MXN")["currency"] == "MXN"
assert P("AAPL", "<", "3500", "pesos")["currency"] == "MXN"
assert P("NVDA", "-5%") == {"symbol": "NVDA", "kind": "pct", "op": "<", "value": 5.0, "currency": None}
assert P("NVDA", "+3%")["op"] == ">" and P("NVDA", "±4%")["op"] == "±" and P("NVDA", "cae", "5%")["op"] == "<"
for bad in ([], ["NVDA"], ["NVDA", "mucho"]):
    try:
        pa.parse_alert(bad); raise AssertionError(bad)
    except pa.AlertParseError:
        pass
print("parser ok")

state = {"NVDA": [180.0, 182.0, "USD"], "AAPL": [200.0, 201.0, "USD"], "MXN=X": [18.0, 18.0, "MXN"]}
class M:
    def quote(self, s):
        if s not in state: raise MarketDataError("x")
        p, prev, cur = state[s]
        return {"symbol": s, "name": s, "price": p, "prev_close": prev, "change_pct": (p/prev-1)*100,
                "currency": cur, "last_date": date.today(), "market_time": None}
    def resolve(self, s):
        return (s.upper(), s.upper() + " Corp") if s.upper() in state else None

tmp = Path(tempfile.mkdtemp())
m = M(); A = pa.PriceAlerts(m, FX(m), path=tmp / "a.json")
a1, _ = A.add(P("NVDA", "150"))             # está en 180 -> avisar al bajar
assert a1["op"] == "<" and a1["currency"] == "USD"
a2, _ = A.add(P("AAPL", ">", "3700", "MXN"))  # 200*18 = 3600 MXN
a3, _ = A.add(P("NVDA", "-5%"))
assert A.check() == []
state["NVDA"][0] = 149.5                     # -17.9% en el día
fired = A.check()
assert {f[0]["id"] for f in fired} == {a1["id"], a3["id"]}, fired
for a, q, v in fired: print(pa.trigger_text(a, q, v))
assert A.check() == []                       # no se repite
state["AAPL"][0] = 206.0                     # 3708 MXN
f = A.check(); assert len(f) == 1 and f[0][0]["id"] == a2["id"]; print(pa.trigger_text(*f[0]))
assert A.rearm(a1["id"])["active"] and len(A.check()) == 1
print([pa.describe(a) for a in A.active()])
assert A.remove_symbol("NVDA") == 2
try:
    A.add(P("ZZZZ", "<", "1")); raise AssertionError
except pa.AlertParseError as e:
    print("símbolo malo:", e)
print("alertas ok")

# Integración servidor
from services import telegram_bot as tgm
calls = []
def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
srv = server.Server(); core = srv.core
core.market = m; core.fx = FX(m)
core.alerts = pa.PriceAlerts(m, core.fx, on_trigger=core._on_price_alert, path=tmp / "b.json")
print(core.command("/alerta NVDA < 140"))
print(core.command("/alertas"))
print(srv.brain._run_tool("set_price_alert", {"symbol": "AAPL", "condition": "+3%"}))
state["NVDA"][0] = 139.0
calls.clear()
for a, q, v in core.alerts.check(): core._on_price_alert(a, q, v)
msgs = [p for meth, p in calls if meth == "sendMessage"]
assert msgs and msgs[0]["disable_notification"] is False and msgs[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].startswith("pa:re:")
aid = msgs[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
print(srv.on_callback(111, f"pa:re:{aid}"), "|", srv.on_callback(111, f"pa:del:{aid}"))
print(core.command("/quitaralerta AAPL"))
assert core.events and core.events[-1]["kind"] == "alert"
print("\nALERTAS OK")
