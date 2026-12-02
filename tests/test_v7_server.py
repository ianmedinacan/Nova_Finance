import os, sys, time
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
exec(open("test_v6.py").read().split("# ---------------- riesgo")[0])
from services import telegram_bot as tgm
calls = []
def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
srv = server.Server(); core = srv.core
core.market, core.fx, core.portfolio, core.watchlist, core.calendar, core.history = m, fx, P, WL, C, H
CETES_JSON = {"accounts": [{"broker": "CETESdirecto", "account_label": "CETESdirecto", "account_currency": "MXN",
    "as_of": "2026-11-30", "cash": 120.5, "positions": [],
    "fixed_income": [{"name": "CETES 28 días", "type": "CETES", "amount": "30,000", "rate": "10.15%", "maturity": "2026-12-26"},
                     {"name": "BONDDIA", "type": "fondo de deuda", "amount": 5000, "rate": None}]}]}
class Brain:
    def is_ready(self): return True
    def complete_json_blocks(self, system, blocks, max_tokens=4000): return CETES_JSON
core.brain = Brain()
text, buttons = srv.on_file(111, b"%PDF-1.4 x", "cetes.pdf", "application/pdf", "")
print(text); assert "CETES 28 días" in text and "Renta fija" in text
pid = buttons[0][0][1].split(":")[2]
saved = []; srv.tg.send = lambda t, chat_id=None, **k: saved.append(t)
srv.on_callback(111, f"pf:ok:{pid}"); time.sleep(0.8)
assert saved[0].startswith("✅ Guardado"), saved[0]
txt = core.command("/portafolio texto", origin="api")
assert "CETESdirecto" in txt and "BONDDIA" in txt, txt[-400:]
assert "CETESdirecto" in core.command("/portafolio cuentas", origin="api")
print(srv.on_text(111, '/rentafija "Cajita Nu" 25,000 9.5%'))
print(srv.on_text(111, "/rentafija Treasury 2000 4.3% 2027-06-30 USD"))
r = srv.on_text(111, "/rentafija"); print(r); assert "Treasury" in r and "US$" in r
print(srv.on_text(111, "/quitarrentafija treasury"))
calls.clear(); assert srv.on_text(111, "/distribucion") is None and calls[0][0] == "sendPhoto", calls
print("caption:", calls[0][1]["caption"])
calls.clear(); assert srv.on_text(111, "/grafica 1m") is None and calls[0][0] == "sendPhoto"
r = core.command("/distribucion", origin="api"); assert "Renta fija" in r and "envió" in r
print("\nV7 SERVER OK")
