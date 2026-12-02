"""
server.py
---------
Nova en modo SERVIDOR (24/7, sin ventana). Pensado para un VPS con Docker.

  - Te habla por Telegram: alertas de bolsa, resúmenes del lunes y viernes,
    recordatorios y chat con Claude.
  - Expone una API privada para que el orbe de tu PC muestre lo mismo.

Ejecuta con:   python server.py      (o:  docker compose up -d)
Guía completa: DEPLOY.md
"""

import json
import os
import re
import secrets
import signal
import threading
import time

os.environ.setdefault("RUNNING_ON_SERVER", "true")

from config import settings  # noqa: E402
from core.ai_brain import AIBrain  # noqa: E402
from core.bot_core import BotCore  # noqa: E402
from core.reminders import ReminderManager  # noqa: E402
from services import db  # noqa: E402
from services.api_server import ApiServer  # noqa: E402
from services.statement_parser import StatementError, summary_text  # noqa: E402
from services.telegram_bot import TelegramBot  # noqa: E402
from services.web_tools import get_time, get_weather  # noqa: E402

FEEDBACK_PATH = settings.DATA_DIR / "feedback.jsonl"


def save_feedback(rec: dict):
    """Votos 👍/👎 de noticias → tabla news_feedback (antes data/feedback.jsonl)."""
    base = db.for_path(FEEDBACK_PATH)
    if not base.count("news_feedback") and FEEDBACK_PATH.exists():
        try:
            old = [json.loads(x) for x in FEEDBACK_PATH.read_text(encoding="utf-8").splitlines() if x.strip()]
        except Exception:
            old = None
        if old is not None:
            db.migrate(FEEDBACK_PATH, "Votos de noticias", lambda: _insert_feedback(base, old), len(old),
                       lambda: base.count("news_feedback"))
    _insert_feedback(base, [rec])


def _insert_feedback(base, recs: list[dict]):
    with base.tx() as c:
        c.executemany("INSERT INTO news_feedback (user, ts, key, vote, title) VALUES (?, ?, ?, ?, ?)",
                      [(db.USER, r.get("ts"), r.get("key"), r.get("vote"), r.get("title")) for r in recs])

# Menú "/" de Telegram: solo lo principal (todo lo demás sigue funcionando y está en /menu y /ayuda todo).
TG_COMMANDS = [
    ("menu", "Todo con botones, por grupos"),
    ("portafolio", "Tus inversiones consolidadas"),
    ("rendimiento", "Rendimiento real vs índices"),
    ("noticias", "Resumen del día con links"),
    ("riesgo", "Score de riesgo 0-100"),
    ("alertas", "Tus alertas de precio"),
    ("saldo", "Consumo de Claude"),
    ("ayuda", "Cómo usarme"),
]

# /menu: grupos -> botones. "rc:<comando>" ejecuta el comando; "mn:<grupo>" abre un grupo.
MENU_MAIN = [[("💼 Mi dinero", "mn:dinero"), ("📈 Mercado", "mn:mercado")],
             [("🧭 Riesgo", "mn:riesgo"), ("🔔 Alertas", "mn:alertas")],
             [("⚙️ Ajustes", "mn:ajustes"), ("❓ Ayuda", "rc:/ayuda")]]
MENU = {
    "dinero": ("💼 Mi dinero", [
        [("Portafolio", "rc:/portafolio"), ("Rendimiento real", "rc:/rendimiento")],
        [("Distribución", "rc:/distribucion"), ("Gráfica 3 meses", "rc:/grafica 3m")],
        [("Dividendos", "rc:/dividendos"), ("Renta fija", "rc:/rentafija")],
        [("Movimientos", "rc:/movimientos"), ("Por cuenta", "rc:/portafolio cuentas")],
        [("Ingresos por mes (12m)", "rc:/totales ingresos 12m por=mes"),
         ("Ingresos por emisora", "rc:/totales ingresos 12m por=emisora")]]),
    "mercado": ("📈 Mercado", [
        [("Noticias del día", "rc:/noticias"), ("Noticias en vivo", "rc:/mercado")],
        [("Cotizar mi lista", "rc:/cotizar"), ("Cómo va hoy", "rc:/animo")],
        [("Calendario", "rc:/calendario"), ("Mi lista", "rc:/lista")],
        [("Resumen lunes", "rc:/resumen lunes"), ("Resumen viernes", "rc:/resumen viernes")]]),
    "riesgo": ("🧭 Riesgo", [
        [("Score de riesgo", "rc:/riesgo"), ("Frontera eficiente", "rc:/frontera")],
        [("Riesgo en detalle", "rc:/riesgo detalle")]]),
    "alertas": ("🔔 Alertas", [
        [("Mis alertas", "rc:/alertas"), ("Cómo crear una", "rc:/alerta")],
        [("Silencio 1 hora", "rc:/silencio 60"), ("Reactivar avisos", "rc:/avisos")]]),
    "ajustes": ("⚙️ Ajustes", [
        [("Saldo de Claude", "rc:/saldo"), ("Diagnóstico", "rc:/diagnostico")],
        [("Estado del servidor", "rc:/estado"), ("Respaldo", "rc:/respaldo")],
        [("Precios BMV (Google)", "rc:/hojaprecios"), ("Mis cuentas", "rc:/cuentas")],
        [("Copiar a MotherDuck", "rc:/sincronizar")],
        [("Todos los comandos", "rc:/ayuda todo")]]),
}
MENU_TEXT = ("¿Qué quieres ver? Elige un grupo.\n"
             "También puedes escribirme normal o mandarme un estado de cuenta.")



class TelegramNotifier:
    """Lo que el núcleo quiere avisar, llega a Telegram."""

    def __init__(self):
        self.bot: TelegramBot | None = None
        self.dnd_until = 0.0

    def dnd_active(self) -> bool:
        return time.time() < self.dnd_until or settings.in_quiet_hours()

    def _send(self, text, silent=False, buttons=None):
        if self.bot and self.bot.allowed:
            self.bot.send(text, silent=silent, buttons=buttons)
        else:
            print(f"[aviso sin Telegram] {text[:200]}")

    def notify(self, text, kind="info", important=False, chat_text="", item_keys=None, buttons=None):
        # En horas silenciosas / "no molestar" el mensaje llega igual, pero sin sonido.
        silent = self.dnd_active() and not important
        if item_keys:
            k = item_keys[0]
            buttons = [[("👍 Útil", f"fb:+:{k}"), ("👎 No me sirve", f"fb:-:{k}")]]
        self._send(chat_text or text, silent=silent, buttons=buttons)

    def message(self, text):
        self._send(text)

    def photo(self, path: str, caption: str = ""):
        if self.bot and self.bot.allowed:
            self.bot.send_photo(path, caption=caption)

    def document(self, path: str, caption: str = ""):
        if self.bot and self.bot.allowed:
            self.bot.send_document(path, caption=caption)

    def report(self, report, auto: bool):
        self._send(report.text, silent=self.dnd_active())
        if report.path and self.bot and self.bot.allowed:
            self.bot.send_document(report.path, caption="Versión para abrir en el navegador 📄")


class Server:
    def __init__(self):
        self.notifier = TelegramNotifier()
        self.core = BotCore(self.notifier)
        self.reminders = ReminderManager(
            on_fire=lambda m: self.notifier.notify(m, kind="alert", important=True))
        registry = {
            **self.core.tools(),
            "create_reminder": lambda message, minutes: self.reminders.add_reminder_in(message, minutes),
            "get_weather": lambda city=settings.DEFAULT_CITY: get_weather(city or settings.DEFAULT_CITY),
            "get_time": get_time,
            "do_not_disturb": lambda minutes=60: self._dnd(int(minutes)),
        }
        self.brain = AIBrain(registry, surface="telegram")
        self.core.attach_brain(self.brain)

        self.api = ApiServer(self.core)
        self.tg = None
        if settings.TELEGRAM_BOT_TOKEN:
            self.tg = TelegramBot(settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_ALLOWED_CHAT_IDS,
                                  on_text=self.on_text, on_callback=self.on_callback,
                                  on_file=self.on_file)
            self.notifier.bot = self.tg
        self._stop = threading.Event()
        self._pending: dict[str, tuple[float, dict]] = {}   # estados de cuenta por confirmar

    # ------------------------------------------------------------ estados de cuenta
    def on_file(self, chat_id: int, data: bytes, filename: str, mime: str, caption: str):
        """Te llega un estado de cuenta: lo leo y te pido confirmación."""
        password = None
        m = re.search(r"(?:clave|contraseña|password|pass)\s*[:=]?\s*(\S+)", caption or "", re.I)
        if m:
            password = m.group(1)
        self.notifier._send("📄 Recibido. Leyendo tu estado de cuenta… (puede tardar ~30 s)", silent=True)
        try:
            parsed = self.core.analyze_statement(data, filename, mime, password)
        except StatementError as e:
            msg = str(e)
            if msg == "PASSWORD":
                return ("🔒 Ese PDF tiene contraseña. Reenvíamelo escribiendo en el comentario del "
                        "archivo:  clave TU_CONTRASEÑA\n(o mándame una captura de la sección de posiciones).")
            if msg == "BADPASSWORD":
                return "🔒 La contraseña no abrió el PDF. Revísala y vuelve a mandarlo."
            return f"No pude leerlo: {msg}"
        finally:
            del data                      # el archivo no se guarda
        # Limpia pendientes viejos (más de 1 hora).
        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if now - v[0] < 3600}
        pid = secrets.token_hex(4)
        self._pending[pid] = (now, parsed)
        buttons = [[("✅ Guardar", f"pf:ok:{pid}"), ("❌ Cancelar", f"pf:no:{pid}")]]
        return summary_text(parsed), buttons

    # ------------------------------------------------------------ Telegram
    def on_text(self, chat_id: int, text: str) -> str | None:
        t = text.strip()
        if t.startswith("/"):
            cmd = t[1:].split()[0].lower().split("@")[0] if len(t) > 1 else ""
            args = t.split()[1:]
            if cmd in ("silencio", "nomolestar", "dnd"):
                return self._dnd(int(args[0]) if args and args[0].isdigit() else 60)
            if cmd in ("avisos", "activar"):
                return self._dnd(0)
            if cmd in ("olvidar", "reset"):
                self.brain.reset()
                return "Listo, empecé una conversación nueva."
            if cmd == "start":
                self.tg.send(f"¡Hola! Soy {settings.ASSISTANT_NAME} 🔵\n"
                             "Sigo tu portafolio, te aviso de noticias y precios que te importan y cada noche "
                             "te mando el resumen del día.\n\n" + MENU_TEXT, chat_id=chat_id, buttons=MENU_MAIN)
                return None
            if cmd in ("menu", "menú") and not args:
                self.tg.send(MENU_TEXT, chat_id=chat_id, buttons=MENU_MAIN)
                return None
            reply = self.core.command(t)
            if reply is not None:
                return reply or None
            return "No conozco ese comando. Escribe /ayuda."
        return self.brain.chat(t)

    def on_callback(self, chat_id: int, data: str) -> str | None:
        if data.startswith("mn:"):
            key = data[3:]
            if key == "main" or key not in MENU:
                self.tg.send(MENU_TEXT, chat_id=chat_id, buttons=MENU_MAIN)
                return None
            title, rows = MENU[key]
            self.tg.send(title, chat_id=chat_id, buttons=rows + [[("⬅️ Menú", "mn:main")]])
            return None
        if data.startswith("rc:"):
            cmd = data[3:]

            def run():
                try:
                    reply = self.on_text(chat_id, cmd)
                except Exception as e:
                    reply = f"Algo falló: {e}"
                if reply:
                    self.tg.send(reply, chat_id=chat_id)
            threading.Thread(target=run, daemon=True).start()
            return "⏳ " + cmd
        if data.startswith("pf:"):
            _, action, pid = (data.split(":", 2) + ["", ""])[:3]
            item = self._pending.pop(pid, None)
            if not item:
                return "Ese estado de cuenta ya expiró; vuelve a mandarlo."
            if action == "ok":
                threading.Thread(target=lambda: self.tg.send(self.core.save_statement(item[1]),
                                                             chat_id=chat_id), daemon=True).start()
                return "Guardando…"
            return "Cancelado, no guardé nada."
        if data.startswith("pa:"):
            _, action, aid = (data.split(":", 2) + ["", ""])[:3]
            if not aid.isdigit():
                return None
            if action == "re":
                a = self.core.alerts.rearm(int(aid))
                return "🔁 Reactivada: te vuelvo a avisar." if a else "Esa alerta ya no existe."
            self.core.alerts.remove(int(aid))
            return "🗑 Alerta borrada."
        if data.startswith("fb:"):
            _, vote, key = (data.split(":", 2) + ["", ""])[:3]
            title = ""
            for n in reversed(self.core.market_news._log):
                if n.key == key:
                    title = n.title
                    break
            rec = {"ts": time.time(), "key": key, "vote": vote, "title": title}
            save_feedback(rec)
            return "¡Gracias! Lo anoto 👍" if vote == "+" else "Anotado, ajustaré el filtro 👌"
        return None

    def _dnd(self, minutes: int) -> str:
        self.notifier.dnd_until = time.time() + minutes * 60 if minutes > 0 else 0.0
        return (f"🔕 Por {minutes} min tus avisos llegarán sin sonido." if minutes > 0
                else "🔔 Avisos con sonido otra vez.")

    # ------------------------------------------------------------ ciclo
    def run(self):
        print(f"[{settings.ASSISTANT_NAME}] servidor iniciando · hora local {time.strftime('%Y-%m-%d %H:%M %Z')}")
        if not self.brain.is_ready():
            print("[!] ANTHROPIC_API_KEY no configurada: sin chat ni calificación con IA.")
        if self.tg:
            if not settings.TELEGRAM_ALLOWED_CHAT_IDS:
                print("[!] TELEGRAM_ALLOWED_CHAT_IDS vacío: escríbele a tu bot y te dirá tu ID.")
            self.tg.start()
            self.tg.set_commands(TG_COMMANDS)
        else:
            print("[!] TELEGRAM_BOT_TOKEN vacío: no habrá avisos al celular.")
        self.core.start()
        self.api.start()
        self.notifier._send(f"🟢 {settings.ASSISTANT_NAME} v{settings.VERSION} en línea en el servidor.", silent=True)
        if settings.api_key_problem():
            self.notifier._send(f"⚠️ {settings.api_key_problem()}\nMientras tanto los comandos con / sí "
                                "funcionan, pero el chat, la calificación de noticias y la lectura de "
                                "estados de cuenta no.")

        signal.signal(signal.SIGTERM, lambda *a: self._stop.set())
        signal.signal(signal.SIGINT, lambda *a: self._stop.set())
        while not self._stop.is_set():
            self._stop.wait(1)
        print("Deteniendo…")
        for svc in (self.core, self.api, self.tg):
            try:
                if svc:
                    svc.stop()
            except Exception:
                pass
        self.reminders.cancel_all()


if __name__ == "__main__":
    Server().run()
