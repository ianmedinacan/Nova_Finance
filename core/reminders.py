"""
core/reminders.py
-----------------
Recordatorios ("recuérdame en 20 minutos..."). Cada uno vive en un
threading.Timer y al vencer llama on_fire(mensaje).
"""

import threading
from datetime import datetime, timedelta


class ReminderManager:
    """
    Gestiona recordatorios. Cada recordatorio dispara un 'callback'
    (normalmente: mostrar notificación + hablar) a la hora indicada.

    Usa threading.Timer, así que cada recordatorio vive en su propio hilo
    en segundo plano y no bloquea la interfaz.
    """

    def __init__(self, on_fire):
        # on_fire(mensaje) es la función que se ejecuta cuando suena el recordatorio.
        self._on_fire = on_fire
        self._timers: list[threading.Timer] = []

    def add_reminder(self, message: str, when: datetime) -> str:
        """Programa un recordatorio para una fecha/hora absoluta (datetime)."""
        delay = (when - datetime.now()).total_seconds()
        if delay <= 0:
            return "Esa hora ya pasó, no puedo programar el recordatorio."

        timer = threading.Timer(delay, self._fire, args=(message,))
        timer.daemon = True
        timer.start()
        self._timers.append(timer)
        return f"Recordatorio programado para las {when.strftime('%H:%M')}: {message}"

    def add_reminder_in(self, message: str, minutes: float) -> str:
        """Programa un recordatorio dentro de X minutos a partir de ahora."""
        when = datetime.now() + timedelta(minutes=minutes)
        return self.add_reminder(message, when)

    def _fire(self, message: str):
        """Se ejecuta cuando vence el temporizador."""
        try:
            self._on_fire(f"⏰ Recordatorio: {message}")
        except Exception:
            pass

    def cancel_all(self):
        """Cancela todos los recordatorios pendientes (al cerrar la app)."""
        for t in self._timers:
            t.cancel()
        self._timers.clear()
