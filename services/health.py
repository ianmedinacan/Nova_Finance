"""
services/health.py
------------------
Nova se cuida sola:
  - Te avisa si Yahoo deja de dar precios, si las noticias dejan de llegar
    o si la IA falla varias veces seguidas (por ejemplo, sin saldo). Y te
    avisa cuando se recupera.
  - /estado: tiempo encendido, memoria, disco y última vez que todo funcionó.
  - Respaldo semanal de tus datos (portafolio, lista, alertas, historial) en
    un .zip que te llega por Telegram.
"""

import os
import shutil
import threading
import time
import zipfile
from datetime import datetime

from config import settings
from services import rss
from services.market_mood import market_open_now

_START = time.time()


def _rss_mb() -> float | None:
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except Exception:
        return None
    return None


def _ago(ts: float) -> str:
    if not ts:
        return "nunca"
    s = int(time.time() - ts)
    if s < 90:
        return "hace un momento"
    if s < 5400:
        return f"hace {s // 60} min"
    if s < 172800:
        return f"hace {s // 3600} h"
    return f"hace {s // 86400} días"


class HealthMonitor:
    """checks: (clave, descripción, función que devuelve (ok: bool, detalle: str) o None para ignorar)."""

    def __init__(self, core, notify):
        self.core = core
        self.notify = notify               # notify(text, important=False)
        self._stop = threading.Event()
        self._down: dict[str, float] = {}  # clave -> desde cuándo falla (ya avisado)

    def start(self):
        if settings.HEALTH_ALERTS:
            threading.Thread(target=self._loop, daemon=True, name="health").start()

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------ revisiones
    def _checks(self) -> list[tuple[str, str, tuple[bool, str] | None]]:
        md = self.core.market
        brain = self.core.brain
        now = time.time()
        out = []
        # Precios: solo importa con el mercado abierto y si hay algo que seguir.
        if market_open_now() and (self.core.watchlist.symbols() or self.core.portfolio.has_positions()):
            stale = md.last_ok and now - md.last_ok > 45 * 60 and md.consecutive_fail >= 3
            out.append(("precios", "precios de Yahoo", (not stale, md.last_error[:160])))
        # Noticias: si en 3 h ningún feed respondió.
        if rss.STATS["last_ok"]:
            out.append(("noticias", "noticias (RSS)", (now - rss.STATS["last_ok"] < 3 * 3600,
                                                       rss.STATS.get("last_error", "")[:160])))
        # IA: clave inválida o sin saldo -> aviso inmediato. Saturación/errores pasajeros ->
        # solo si lleva más de 20 min fallando.
        if brain and brain.is_ready():
            errs = getattr(brain, "consecutive_errors", 0)
            since = getattr(brain, "first_error_ts", 0) or now
            auth = getattr(brain, "auth_failed", lambda: False)()
            down = auth or (errs >= 3 and now - since > 20 * 60)
            detail = getattr(brain, "last_error", "")[:200]
            if auth:
                detail += "\n→ Revisa ANTHROPIC_API_KEY (debe empezar con sk-ant-api…) y tu saldo en console.anthropic.com."
            out.append(("ia", "la IA (Claude)", (not down, detail)))
        return out

    def _loop(self):
        self._stop.wait(90)
        while not self._stop.is_set():
            try:
                for key, label, res in self._checks():
                    ok, detail = res
                    if not ok and key not in self._down:
                        self._down[key] = time.time()
                        self.notify(f"⚠️ Problema con {label}: lleva un rato fallando.\n{detail}\n"
                                    "Te aviso cuando se recupere. Revisa /estado.")
                    elif ok and key in self._down:
                        since = self._down.pop(key)
                        self.notify(f"✅ {label[0].upper() + label[1:]} funcionando otra vez "
                                    f"(estuvo caído ~{max(1, int((time.time() - since) / 60))} min).")
            except Exception as e:
                print(f"[Health] {e}")
            self._stop.wait(300)

    # ------------------------------------------------------------ /estado
    def status_text(self) -> str:
        md = self.core.market
        up = int(time.time() - _START)
        mem = _rss_mb()
        try:
            disk = shutil.disk_usage(str(settings.DATA_DIR))
            disk_txt = f"{disk.free / 1e9:.1f} GB libres de {disk.total / 1e9:.0f} GB"
        except Exception:
            disk_txt = "?"
        brain = self.core.brain
        problem = settings.api_key_problem()
        lines = [f"🩺 {settings.ASSISTANT_NAME} v{settings.VERSION} — encendido hace "
                 f"{up // 86400} d {up % 86400 // 3600} h {up % 3600 // 60} min",
                 f"• Memoria: {mem:.0f} MB" if mem else "• Memoria: (no disponible)",
                 f"• Disco: {disk_txt}",
                 f"• Precios OK: {_ago(md.last_ok)}" + (f" · error reciente: {md.last_error[:80]}"
                                                         if md.consecutive_fail else ""),
                 f"• Noticias OK: {_ago(rss.STATS['last_ok'])}",
                 f"• IA: {'lista' if brain and brain.is_ready() else 'sin configurar'}"
                 + (f" · última respuesta {_ago(getattr(brain, 'last_ok', 0))}" if getattr(brain, "last_ok", 0) else "")
                 + (f" · ⚠ {brain.consecutive_errors} errores seguidos" if getattr(brain, "consecutive_errors", 0) else ""),
                 f"• Portafolio: {len(self.core.portfolio.positions())} posiciones · lista: "
                 f"{len(self.core.watchlist.symbols())} · alertas activas: {len(self.core.alerts.active())}"]
        if problem:
            lines.append(f"• ⚠ {problem}")
        if self._down:
            lines.append("• Fallando ahora: " + ", ".join(self._down))
        return "\n".join(lines)


def make_backup() -> str:
    """Zip con tus datos importantes: copia consistente de nova.db (+ archivos sueltos). Devuelve la ruta."""
    from services import db
    stamp = datetime.now().strftime("%Y%m%d")
    path = settings.REPORTS_DIR / f"respaldo_nova_{stamp}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        snap = settings.REPORTS_DIR / f".nova_{stamp}.db"
        try:
            db.main_db().backup_to(snap)
            z.write(snap, arcname="nova.db")
        finally:
            snap.unlink(missing_ok=True)
        # Por si alguno no se ha migrado aún (o versiones anteriores).
        for name in ("portfolio.json", "watchlist.json", "price_alerts.json", "history.csv", "ledger.json",
                     "feedback.jsonl", "report_state.json"):
            f = settings.DATA_DIR / name
            if f.exists():
                z.write(f, arcname=name)
    # Conserva solo los últimos 8 respaldos.
    olds = sorted(settings.REPORTS_DIR.glob("respaldo_nova_*.zip"))[:-8]
    for o in olds:
        try:
            os.remove(o)
        except Exception:
            pass
    return str(path)
