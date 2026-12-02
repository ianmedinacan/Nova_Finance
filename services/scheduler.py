"""
services/scheduler.py
---------------------
Tareas que corren una vez al día a cierta hora (foto del portafolio,
aviso de resultados, respaldo del domingo...). Si el equipo estaba apagado
a esa hora, la tarea corre al encender, pero solo el mismo día.
"""

import json
import threading
from datetime import datetime

from config import settings

_STATE = settings.DATA_DIR / "jobs_state.json"


class DailyJobs:
    def __init__(self):
        self._jobs: list[dict] = []
        self._stop = threading.Event()
        try:
            self._state = json.loads(_STATE.read_text(encoding="utf-8"))
        except Exception:
            self._state = {}

    def add(self, name: str, hhmm: tuple[int, int], fn, weekdays=range(7)):
        self._jobs.append({"name": name, "hhmm": hhmm, "fn": fn, "weekdays": set(weekdays)})

    def due(self, now: datetime) -> list[dict]:
        today = now.date().isoformat()
        return [j for j in self._jobs
                if now.weekday() in j["weekdays"] and (now.hour, now.minute) >= j["hhmm"]
                and self._state.get(j["name"]) != today]

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="daily-jobs").start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(60)
        while not self._stop.is_set():
            now = datetime.now()
            for job in self.due(now):
                self._state[job["name"]] = now.date().isoformat()
                try:
                    _STATE.write_text(json.dumps(self._state), encoding="utf-8")
                except Exception:
                    pass
                try:
                    job["fn"]()
                except Exception as e:
                    print(f"[Jobs] {job['name']}: {e}")
            self._stop.wait(30)
