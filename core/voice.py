"""
core/voice.py
-------------
Voz del asistente (solo HABLAR, para recordatorios y avisos que tú elijas).
Usa pyttsx3 con las voces de Windows (funciona sin internet) en un hilo propio,
porque pyttsx3 no es seguro si se llama desde varios hilos a la vez.
"""

import queue
import threading

from config import settings

try:
    import pyttsx3
except Exception:          # en el servidor no hay voz
    pyttsx3 = None


class VoiceEngine:
    def __init__(self):
        self._q: "queue.Queue[str | None]" = queue.Queue()
        if settings.TTS_ENABLED and pyttsx3 is not None:
            threading.Thread(target=self._worker, daemon=True, name="tts").start()

    def _worker(self):
        try:
            import comtypes          # SAPI5 de Windows usa COM: hay que iniciarlo en este hilo
            comtypes.CoInitialize()
        except Exception:
            pass
        try:
            engine = pyttsx3.init()
        except Exception as e:
            print(f"[Voice] No se pudo iniciar la voz: {e}")
            return
        engine.setProperty("rate", settings.TTS_RATE)
        for voice in engine.getProperty("voices"):
            name = (voice.name or "").lower()
            if any(k in name for k in ("spanish", "español", "helena", "sabina", "laura")):
                engine.setProperty("voice", voice.id)
                break
        while True:
            text = self._q.get()
            if text is None:
                break
            try:
                engine.say(text)
                engine.runAndWait()
            except Exception:
                pass

    def speak(self, text: str):
        if settings.TTS_ENABLED and text and pyttsx3 is not None:
            self._q.put(text)

    def shutdown(self):
        self._q.put(None)
