import os, sys, time
os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "123:ABC", "TELEGRAM_ALLOWED_CHAT_IDS": "111", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from services import telegram_bot as tgm
calls = []
def fake_call(self, method, http_timeout=30, **params):
    calls.append((method, params))
    if method == "getUpdates": time.sleep(0.2); return []
    return {"ok": True}
tgm.TelegramBot._call = fake_call
import server
from core import bot_core
srv = server.Server(); core = srv.core

# ayuda corta y completa
h = srv.on_text(111, "/ayuda"); assert h.startswith("Nova · cómo usarme") and len(h) < 800, len(h)
full = srv.on_text(111, "/ayuda todo"); assert "💼 MI DINERO" in full and "/borrarmovimiento" in full
# todo comando de la ayuda completa sigue existiendo
import re
for c in set(re.findall(r"/([a-záéíóú]+)", full)):
    if c in ("silencio", "avisos", "olvidar"):
        continue
    r = core.command("/" + c, origin="api") if c not in ("respaldo", "resumen", "noticias", "riesgo", "frontera",
                                                         "grafica", "distribucion", "portafolio", "rendimiento",
                                                         "hojaprecios") else "skip"
    assert r is not None, c
# menú "/" de Telegram corto
assert len(server.TG_COMMANDS) <= 8 and server.TG_COMMANDS[0][0] == "menu"

# /menu manda botones
calls.clear(); assert srv.on_text(111, "/menu") is None
msg = [c for c in calls if c[0] == "sendMessage"][-1][1]
kb = msg["reply_markup"]["inline_keyboard"]; assert len(kb) == 3 and kb[0][0]["callback_data"] == "mn:dinero"
# /start: saludo + menú
calls.clear(); srv.on_text(111, "/start")
assert "¡Hola!" in calls[-1][1]["text"] and calls[-1][1]["reply_markup"]
# abrir cada grupo y probar que todos sus botones son comandos válidos
for key, (title, rows) in server.MENU.items():
    calls.clear(); assert srv.on_callback(111, f"mn:{key}") is None
    m = calls[-1][1]; assert title in m["text"]
    btns = [b for row in m["reply_markup"]["inline_keyboard"] for b in row]
    assert btns[-1]["callback_data"] == "mn:main"
    for b in btns[:-1]:
        data = b["callback_data"]; assert data.startswith("rc:/") and len(data.encode()) <= 64, data
        cmd = data[3:]
        name = cmd[1:].split()[0]
        if name in ("silencio", "avisos", "ayuda"):
            continue
        assert core.command(cmd if name not in ("respaldo", "resumen") else "/ayuda", origin="api") is not None, cmd
print("botones ok")
# un botón ejecuta el comando y manda la respuesta
calls.clear()
assert srv.on_callback(111, "rc:/ayuda").startswith("⏳")
time.sleep(0.5)
assert any(c[0] == "sendMessage" and "cómo usarme" in c[1]["text"] for c in calls), calls
calls.clear(); srv.on_callback(111, "mn:main"); assert calls[-1][1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "💼 Mi dinero"
# en el orbe (sin botones) /menu muestra la ayuda agrupada
assert core.command("/menu").startswith("Nova · cómo usarme")
print("\nMENU OK"); os._exit(0)
