import os
import sys
import tempfile
import time
import types
from pathlib import Path

os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC",
                   "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off",
                   "API_TOKEN": "x" * 32, "API_PORT": "18787", "API_BIND": "127.0.0.1",
                   "EMAIL_ENABLED": "false", "MARKET_ENABLED": "true"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from services import telegram_bot as tgm  # noqa: E402

# ---------- helpers de formato
h = tgm.to_html("Hola <b>\n```\nA   1\nB   2\n```\nfin & ya")
assert "<pre>A   1\nB   2</pre>" in h and "&lt;b&gt;" in h and "&amp;" in h, h
long = ("Párrafo " * 50 + "\n\n") * 20 + "```\n" + ("x" * 50 + "\n") * 100 + "```"
parts = tgm.split_message(long, 1000)
assert all(len(p) <= 1010 for p in parts) and all(p.count("```") % 2 == 0 for p in parts), [len(p) for p in parts]
print("formato ok", len(parts), "partes")

# ---------- servidor con Telegram simulado
calls = []


def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates":
        time.sleep(0.2)
        return []
    return {"ok": True}


tgm.TelegramBot._call = fake_call

import server  # noqa: E402

srv = server.Server()
bot = srv.tg
assert bot.allowed == {111}

# Mensaje de un desconocido -> recibe su ID, no se procesa
bot._handle_update({"update_id": 1, "message": {"chat": {"id": 999}, "text": "hola"}})
assert any(m == "sendMessage" and p["chat_id"] == 999 and "999" in p["text"] for m, p in calls), calls
assert bot._jobs.qsize() == 0
print("desconocido rechazado ok")

# Comandos del dueño
assert srv.on_text(111, "/start") is None      # ahora manda saludo + botones del menú
assert "Tu lista" in srv.on_text(111, "/lista") or "vacía" in srv.on_text(111, "/lista")
assert "sin sonido" in srv.on_text(111, "/silencio 5")
assert srv.notifier.dnd_active()
calls.clear()
srv.notifier.notify("📈 Fed sube tasas", kind="market", chat_text="📈 detalle\n```\nA 1\n```", item_keys=["abc123"])
m, p = calls[-1]
assert m == "sendMessage" and p["disable_notification"] is True and p["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "fb:+:abc123", p
assert "<pre>A 1</pre>" in p["text"]
srv.on_text(111, "/avisos")
srv.notifier.notify("⏰ Recordatorio", kind="alert", important=True)
assert calls[-1][1]["disable_notification"] is False
print("notificaciones ok (silenciosa en dnd, con botones)")

# Feedback
server.FEEDBACK_PATH = Path(tempfile.mkdtemp()) / "fb.jsonl"
note = srv.on_callback(111, "fb:-:abc123")
from services import db as _db
_fb = _db.for_path(server.FEEDBACK_PATH).rows("SELECT vote, key FROM news_feedback")
assert "Anotado" in note and [tuple(r) for r in _fb] == [("-", "abc123")], _fb
print("feedback ok")

# Reporte -> texto + documento
rep = types.SimpleNamespace(text="🏁 Cierre\n```\nAAPL +1%\n```", path=__file__, title="🏁 Cierre de semana — x")
calls.clear()
srv.notifier.report(rep, auto=True)
assert [c[0] for c in calls] == ["sendMessage", "sendDocument"], [c[0] for c in calls]
print("reporte ok")

# Worker: mensaje autorizado -> respuesta
bot.start()
calls.clear()
bot._handle_update({"update_id": 2, "message": {"chat": {"id": 111}, "text": "/ayuda"}})
time.sleep(0.6)
sent = [p for m, p in calls if m == "sendMessage" and p["chat_id"] == 111]
assert sent and "/menu" in sent[0]["text"] and "/ayuda todo" in sent[0]["text"], calls
print("worker ok")

# ---------- API + orbe conectado (RemoteCore)
srv.core._push_event("market", "📈 burbuja", "📈 chat")
assert srv.api.start()
import requests  # noqa: E402
base = "http://127.0.0.1:18787"
assert requests.get(base + "/api/health").json() == {"ok": True}
assert requests.get(base + "/api/mood").status_code == 401
H = {"Authorization": "Bearer " + "x" * 32}
assert "last_id" in requests.get(base + "/api/events?since=-1", headers=H).json()
r = requests.post(base + "/api/command", headers=H, json={"text": "/lista"}).json()
assert "reply" in r, r
assert requests.post(base + "/api/command", headers=H, json={"text": "/zzz"}).json() == {"unknown": True}

from config import settings  # noqa: E402
settings.SERVER_URL = base
from core.remote_core import RemoteCore  # noqa: E402
got = []
note_obj = types.SimpleNamespace(notify=lambda *a, **k: got.append((a, k)), on_mood=lambda st: got.append(("mood", st)))
rc = RemoteCore(note_obj)
rc._poll()                       # primera vez: no repite eventos viejos
assert not [g for g in got if g[0] != "mood"], got
srv.core._push_event("market", "📈 nueva alerta", "📈 nueva alerta chat")
rc._poll()
alerts = [g for g in got if g[0] != "mood"]
assert len(alerts) == 1 and alerts[0][0][0] == "📈 nueva alerta", got
print("respuesta remota /lista:", rc.command("/lista")[:40].replace("\n", " "))
assert rc.command("/zzz") is None
print("API + RemoteCore ok")
srv.api.stop()
bot.stop()
print("\nSERVER OK")
