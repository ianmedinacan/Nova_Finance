"""
main.py
-------
Nova en tu PC: el orbe flotante.

Dos modos (automático según tu .env):
  - SOLO        (sin SERVER_URL): el orbe hace todo el trabajo de bolsa y te
                avisa en la pantalla.
  - CONECTADO   (SERVER_URL + API_TOKEN): el servidor hace el trabajo y te avisa
                por Telegram; el orbe muestra lo mismo y manda tus comandos al
                servidor. Así no se duplican avisos.

Ejecuta con:   python main.py   (o doble clic en Iniciar_Asistente.vbs)
"""

import os
import threading

from config import settings
from core.ai_brain import AIBrain
from core.bot_core import HELP, BotCore
from core.reminders import ReminderManager
from core.remote_core import RemoteCore
from core.voice import VoiceEngine
from services.web_tools import get_time, get_weather
from ui.app_window import AssistantWindow


class Assistant:
    def __init__(self):
        self.voice = VoiceEngine()
        self.reminders = ReminderManager(on_fire=self._on_reminder)

        self.core = RemoteCore(self) if settings.CLIENT_MODE else BotCore(self)
        if isinstance(self.core, BotCore):
            self.core.mood._on_change = self.on_mood

        tool_registry = {
            **self.core.tools(),
            "create_reminder": lambda message, minutes: self.reminders.add_reminder_in(message, minutes),
            "get_weather": lambda city=settings.DEFAULT_CITY: get_weather(city or settings.DEFAULT_CITY),
            "get_time": get_time,
            "do_not_disturb": lambda minutes=60: self._dnd(int(minutes)),
        }
        self.brain = AIBrain(tool_registry)
        self.core.attach_brain(self.brain)

        self.ui = AssistantWindow(on_send_text=self._handle_text_input, on_greet=self._on_greet,
                                  on_close=self._shutdown)
        if settings.CLIENT_MODE:
            self.ui.add_message(settings.ASSISTANT_NAME,
                                f"Conectado a tu servidor ({settings.SERVER_URL}). "
                                "Las alertas te llegan a Telegram y aquí.")
        if not self.brain.is_ready():
            self.ui.add_message(settings.ASSISTANT_NAME,
                                "La IA no está configurada (ANTHROPIC_API_KEY en .env). "
                                "Los comandos con / siguen funcionando. Escribe /ayuda.")

    # ============================================================
    #   "Notifier" que usa el núcleo
    # ============================================================
    def notify(self, text, kind="info", important=False, chat_text="", item_keys=None, buttons=None):
        self.ui.notify(text, kind=kind, important=important, chat_text=chat_text)
        if self.ui.dnd_active() and not important:
            return
        if kind == "market" and settings.SPEAK_MARKET_ALERTS:
            self.voice.speak(text.split("\n")[0])
        elif kind == "alert" and settings.SPEAK_PRICE_ALERTS:
            self.voice.speak(text.split("\n")[0])

    def message(self, text):
        self.ui.add_message(settings.ASSISTANT_NAME, text)

    def photo(self, path: str, caption: str = ""):
        self.ui.add_message(settings.ASSISTANT_NAME, f"{caption}\n🖼 Abriendo la gráfica: {path}")
        self._open(path)

    def document(self, path: str, caption: str = ""):
        self.ui.add_message(settings.ASSISTANT_NAME, f"{caption}\n📁 {path}")

    @staticmethod
    def _open(path: str):
        try:
            os.startfile(path)            # Windows: abre con el visor de imágenes
        except Exception:
            pass

    def report(self, report, auto: bool):
        self.ui.add_message(settings.ASSISTANT_NAME, report.text)
        if report.path:
            self.ui.add_message(settings.ASSISTANT_NAME, f"📄 Guardado en: {report.path}")
        if auto:
            extra = " y te lo mandé por correo" if settings.REPORT_BY_EMAIL and settings.EMAIL_ADDRESS else ""
            self.ui.notify(f"{report.title.split(' — ')[0]} listo{extra}. Tócame para verlo.", kind="info")

    def on_mood(self, state):
        self.ui.post(self.ui.set_mood, state)

    # ============================================================
    #   Entradas del usuario
    # ============================================================
    def _handle_text_input(self, text: str):
        threading.Thread(target=self._process, args=(text,), daemon=True).start()

    def _process(self, text: str):
        try:
            respuesta = self._command(text.strip()) if text.strip().startswith("/") else self.brain.chat(text)
        except Exception as e:
            respuesta = f"Algo falló: {e}"
        if respuesta:
            self.ui.add_message(settings.ASSISTANT_NAME, respuesta)
        self.ui.set_status("")

    def _command(self, text: str) -> str:
        parts = text[1:].split()
        cmd = parts[0].lower() if parts else "ayuda"
        args = parts[1:]
        if cmd in ("silencio", "nomolestar", "dnd"):
            return self._dnd(int(args[0]) if args and args[0].isdigit() else 60)
        if cmd in ("avisos", "activar"):
            return self._dnd(0)
        if cmd in ("olvidar", "reset"):
            self.brain.reset()
            return "Listo, empecé una conversación nueva."
        if cmd == "esquina":
            self.ui.post(self.ui.to_corner)
            return "📍 De vuelta en la esquina."
        if cmd in ("ayuda", "help", "?"):
            return HELP.replace("\nO escríbeme", "\n📍 /esquina — regresar el orbe a su esquina\nO escríbeme")
        self.ui.set_status("trabajando…")
        reply = self.core.command(text)
        if reply is None:
            return f"No conozco /{cmd}. Escribe /ayuda."
        if cmd in ("animo", "ánimo"):
            self.on_mood(self.core.mood_state())
        return reply

    def _dnd(self, minutes: int) -> str:
        self.ui.post(self.ui.set_dnd, minutes)
        return (f"🔕 No molestar por {minutes} min. Los avisos se guardan en el chat."
                if minutes > 0 else "🔔 Avisos activados.")

    def _on_reminder(self, mensaje: str):
        self.ui.notify(mensaje, kind="alert", important=True)
        if settings.SPEAK_REMINDERS:
            self.voice.speak(mensaje)

    def _on_greet(self, text="¡Hola!"):
        if settings.SPEAK_GREETINGS:
            self.voice.speak(text)

    # ============================================================
    #   Arranque y cierre
    # ============================================================
    def run(self):
        self.core.start()
        self.ui.protocol("WM_DELETE_WINDOW", self._shutdown)
        try:
            self.ui.mainloop()
        finally:
            self._shutdown()

    def _shutdown(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        try:
            self.core.stop()
            self.reminders.cancel_all()
            self.voice.shutdown()
        finally:
            try:
                self.ui.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    Assistant().run()
