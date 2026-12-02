import os, sys, time, types, tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
exec(open("test_v6.py").read().split("# ---------------- riesgo")[0])   # mercado, portafolio y yfinance falsos
from services import telegram_bot as tgm
calls = []
def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
srv = server.Server(); core = srv.core
core.market, core.fx, core.portfolio, core.watchlist = m, fx, P, WL
core.calendar = C; core.history = H
core.health.core = core
class Brain:
    def is_ready(self): return True
    def complete(self, system, user, max_tokens=800, fast=True, web=False):
        assert web; return "• lun — Decisión de Banxico (MX)\n• mié — **CPI** de EE.UU. (EE.UU.)"
core.brain = Brain()
for c in ("/calendario", "/dividendos", "/riesgo", "/estado"):
    r = srv.on_text(111, c); assert r and "Primero" not in r, (c, r); print(c, "->", r.splitlines()[0])
calls.clear()
assert srv.on_text(111, "/grafica 30") is None          # se envía como foto
assert [m_ for m_, _ in calls] == ["sendPhoto"], calls
calls.clear(); srv.on_text(111, "/respaldo"); assert [m_ for m_, _ in calls] == ["sendDocument"], calls
# API: /grafica devuelve resumen y manda la foto
calls.clear(); r = core.command("/grafica 30", origin="api"); assert "envió" in r and calls[0][0] == "sendPhoto"
# Aviso de resultados
calls.clear(); core._job_earnings()
msg = [p for m_, p in calls if m_ == "sendMessage"][0]["text"]; print(msg); assert "AAPL" in msg and "tienes 10" in msg
# Agenda en resumen
t, h = core._agenda_section("lunes", date.today()); print(t); assert "Banxico" in t and "**" not in t and "<h2" in h
t, h = core._agenda_section("viernes", date.today()); assert "Riesgo" in t
core._job_snapshot(); print("snapshot ok")
print("\nV6 SERVER OK")
