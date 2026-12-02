import os, sys, time, tempfile
from types import SimpleNamespace as NS
from pathlib import Path
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from services import ai_usage as au
tmp = Path(tempfile.mkdtemp())

# ---- precios
u = NS(input_tokens=1_000_000, output_tokens=100_000, cache_creation_input_tokens=0, cache_read_input_tokens=0,
       server_tool_use=NS(web_search_requests=3))
assert abs(au.cost_of("claude-sonnet-4-6", u)[0] - (3 + 1.5 + 0.03)) < 1e-9
assert abs(au.cost_of("claude-haiku-4-5-20251001", u)[0] - (1 + 0.5 + 0.03)) < 1e-9
assert abs(au.cost_of("claude-sonnet-5-5", u)[0] - (2 + 1.0 + 0.03)) < 1e-9
assert au.price_for("claude-haiku-5-5", 50_000) == (0.10, 0.50, 0.125, 0.01)
assert au.price_for("claude-haiku-5-5", 150_000) == au.HAIKU5_LONG
assert au.price_for("modelo-raro") == au.DEFAULT_PRICE
assert au.cost_of("claude-sonnet-4-6", NS(input_tokens=None, output_tokens=10, server_tool_use=None))[0] > 0
print("precios ok")

# ---- saldo y avisos
T = au.UsageTracker(path=tmp / "u.json"); warns = []; T.on_warn = warns.append
small = NS(input_tokens=2000, output_tokens=500)                       # sonnet 4.6: $0.0135
assert T.remaining() is None and "/saldo 10" in T.report()
T.set_balance(3.0)
for _ in range(50): T.record("claude-sonnet-4-6", small)                # $0.675 -> quedan 2.325
assert not warns and abs(T.remaining() - (3 - 50 * 0.0135)) < 1e-9
for _ in range(30): T.record("claude-sonnet-4-6", small)                # quedan 1.92 -> aviso
assert len(warns) == 1 and "Te queda poco saldo" in warns[0], warns
for _ in range(10): T.record("claude-sonnet-4-6", small)                # no repite
assert len(warns) == 1
big = NS(input_tokens=400_000, output_tokens=50_000)                    # $1.95 -> se pasa de cero
T.record("claude-sonnet-4-6", big)
assert len(warns) == 2 and "ya se acabó" in warns[1], warns             # va directo al más grave
T.record("claude-sonnet-4-6", small); assert len(warns) == 2
T.set_balance(20); assert abs(T.remaining() - 20) < 1e-9
T.out_of_credit(); T.out_of_credit()
assert len(warns) == 3 and "ya no tiene saldo" in warns[2]
# persistencia
T2 = au.UsageTracker(path=tmp / "u.json"); assert abs(T2.remaining() - 20) < 1e-9 and T2.month() > 0
r = T2.report(); print(r)
assert "Saldo estimado: $20.00" in r and "claude-sonnet-4-6" in r
print("saldo ok")

# ---- el cerebro registra cada llamada y el error de saldo
au.TRACKER = T3 = au.UsageTracker(path=tmp / "u3.json"); w3 = []; T3.on_warn = w3.append
from core import ai_brain
ai_brain.TRACKER = T3
b = ai_brain.AIBrain({})
class Msgs:
    def __init__(self): self.fail = False
    def create(self, **kw):
        if self.fail:
            raise RuntimeError("Error code: 400 - Your credit balance is too low to access the Anthropic API.")
        return NS(content=[NS(type="text", text="hola")], stop_reason="end_turn",
                  usage=NS(input_tokens=1000, output_tokens=200))
b._client = NS(messages=Msgs())
b._create(model="claude-haiku-4-5", max_tokens=10, messages=[])
assert abs(T3.spent(1) - (1000 * 1 + 200 * 5) / 1e6) < 1e-12
b._client.messages.fail = True
try:
    b._create(model="claude-haiku-4-5", max_tokens=10, messages=[])
except RuntimeError:
    pass
assert w3 and "ya no tiene saldo" in w3[0]
print("cerebro ok")

# ---- comando
from services import telegram_bot as tgm
def fake_call(self, method, http_timeout=30, **params):
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
from core import bot_core
bot_core.AI_USAGE = T3
srv = server.Server()
assert "Aún no sé cuánto saldo" in srv.on_text(111, "/saldo")
r = srv.on_text(111, "/saldo $12.50"); assert "Anotado: $12.50" in r and "Saldo estimado: $12.50" in r
assert "baje de $3.00" in srv.on_text(111, "/saldo aviso 3")
assert "no se ve bien" in srv.on_text(111, "/saldo -4")
assert "/saldo" in srv.core.diagnostics() and "saldo estimado" in srv.core.diagnostics()
assert any(c == "saldo" for c, _ in server.TG_COMMANDS)
print("\nSALDO OK"); os._exit(0)
