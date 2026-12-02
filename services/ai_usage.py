"""
services/ai_usage.py
--------------------
Cuánto gasta Nova en Claude y cuánto saldo te queda (estimado).

La API de Anthropic no tiene un endpoint para consultar el saldo de créditos, así que:
  - Cada respuesta de Claude trae los tokens que usó (entrada, salida, caché y búsquedas web).
    Aquí se multiplican por el precio oficial de cada modelo y se van sumando por día.
  - Tú le dices a Nova cuánto saldo tienes (/saldo 10, en USD, como aparece en
    platform.claude.com/settings/billing) y desde ahí descuenta lo que se va gastando.
  - Avisa cuando el saldo estimado baja de AI_BALANCE_WARN_USD, otra vez cerca de cero, y
    de inmediato si la API responde que ya no hay saldo.

Es una estimación: si usas la misma cuenta de Anthropic en otras apps, ese gasto no se ve aquí.
Vuelve a poner el saldo real de vez en cuando con /saldo.
"""

import json
import threading
from datetime import date, datetime, timedelta

from pathlib import Path

from config import settings
from services import db

_PATH = settings.DATA_DIR / "ai_usage.json"

# USD por millón de tokens: (entrada, salida, escritura de caché 5 min, lectura de caché)
PRICES = [
    ("claude-haiku-5", (0.10, 0.50, 0.125, 0.01)),
    ("claude-sonnet-5", (2.0, 10.0, 2.50, 0.10)),
    ("claude-opus-5", (4.0, 20.0, 5.0, 0.20)),
    ("claude-fable-5", (8.0, 40.0, 10.0, 0.20)),
    ("claude-haiku-4", (1.0, 5.0, 1.25, 0.10)),
    ("claude-sonnet-4", (3.0, 15.0, 3.75, 0.30)),
    ("claude-opus-4", (15.0, 75.0, 18.75, 1.50)),
]
HAIKU5_LONG = (0.50, 2.50, 0.625, 0.05)      # Haiku 5.5 con más de 100k tokens de entrada
DEFAULT_PRICE = (3.0, 15.0, 3.75, 0.30)
WEB_SEARCH_USD = 0.01                         # $10 por 1,000 búsquedas


def price_for(model: str, input_tokens: int = 0) -> tuple[float, float, float, float]:
    m = (model or "").lower()
    for prefix, p in PRICES:
        if m.startswith(prefix):
            if prefix == "claude-haiku-5" and input_tokens > 100_000:
                return HAIKU5_LONG
            return p
    return DEFAULT_PRICE


def _get(obj, name, default=0):
    v = getattr(obj, name, None) if not isinstance(obj, dict) else obj.get(name)
    return default if v is None else v


def cost_of(model: str, usage) -> tuple[float, dict]:
    """Costo en USD de una respuesta (usage = resp.usage de la API)."""
    tin = int(_get(usage, "input_tokens"))
    tout = int(_get(usage, "output_tokens"))
    cw = int(_get(usage, "cache_creation_input_tokens"))
    cr = int(_get(usage, "cache_read_input_tokens"))
    stu = _get(usage, "server_tool_use", None)
    searches = int(_get(stu, "web_search_requests")) if stu else 0
    p_in, p_out, p_cw, p_cr = price_for(model, tin + cw + cr)
    usd = (tin * p_in + tout * p_out + cw * p_cw + cr * p_cr) / 1e6 + searches * WEB_SEARCH_USD
    return usd, {"in": tin, "out": tout, "cache": cw + cr, "web": searches}


def _usd(x: float) -> str:
    return f"${x:,.2f}" if abs(x) >= 0.995 or x == 0 else f"${x:,.3f}"


class UsageTracker:
    """Gasto por día en la tabla ai_usage; saldo, total y avisos en meta (llaves ai.*)."""

    _META = ("total", "balance", "warn_usd", "empty_alert_ts")

    def __init__(self, path=_PATH):
        self._path = Path(path)
        self._lock = threading.Lock()
        self.on_warn = None                  # callback(texto) para avisar por Telegram
        self._db = db.for_path(self._path)
        self._d = {}
        if self._db.get_meta("ai.total") is None and self._path.exists():
            self._migrate()
        self._load()

    def _load(self):
        d = {"days": {}}
        for r in self._db.rows("SELECT * FROM ai_usage WHERE user = ? ORDER BY date", (db.USER,)):
            d["days"][r["date"]] = {"usd": r["usd"] or 0.0, "calls": r["calls"] or 0, "in": r["tokens_in"] or 0,
                                    "out": r["tokens_out"] or 0, "web": r["web_searches"] or 0,
                                    "models": db.loads(r["models"], {}) or {}}
        for k in self._META:
            v = self._db.get_meta(f"ai.{k}")
            if v is not None:
                d[k] = v
        d.setdefault("total", 0.0)
        d.setdefault("balance", None)
        d.setdefault("warn_usd", settings.AI_BALANCE_WARN_USD)
        self._d = d

    def _save(self, days: list[str] | None = None):
        """days=None guarda todos los días; record() solo manda el de hoy (más rápido)."""
        try:
            keys = sorted(self._d["days"]) if days is None else days
            with self._db.tx() as c:
                for k in keys:
                    x = self._d["days"].get(k)
                    if not x:
                        continue
                    c.execute("INSERT OR REPLACE INTO ai_usage (user, date, usd, calls, tokens_in, tokens_out, "
                              "web_searches, models) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                              (db.USER, k, x.get("usd", 0.0), x.get("calls", 0), x.get("in", 0), x.get("out", 0),
                               x.get("web", 0), db.dumps(x.get("models") or {})))
                for k in self._META:
                    if k in self._d:
                        self._db.set_meta(c, f"ai.{k}", self._d[k])
        except Exception as e:
            print(f"[AIUsage] no pude guardar: {e}")

    def _migrate(self):
        try:
            old = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[DB] ai_usage.json ilegible, no se migra: {e}")
            return
        self._d = {k: v for k, v in old.items() if k in self._META}
        self._d["days"] = dict(old.get("days") or {})
        self._d.setdefault("total", 0.0)
        db.migrate(self._path, "Consumo de Claude", self._save, len(self._d["days"]),
                   lambda: self._db.count("ai_usage"))

    # ------------------------------------------------------------ registrar
    def record(self, model: str, usage) -> float:
        if usage is None:
            return 0.0
        usd, parts = cost_of(model, usage)
        today = date.today().isoformat()
        with self._lock:
            d = self._d["days"].setdefault(today, {"usd": 0.0, "calls": 0, "in": 0, "out": 0, "web": 0,
                                                    "models": {}})
            d["usd"] += usd
            d["calls"] += 1
            d["in"] += parts["in"] + parts["cache"]
            d["out"] += parts["out"]
            d["web"] += parts["web"]
            d["models"][model] = d["models"].get(model, 0.0) + usd
            self._d["total"] += usd
            msg = self._check_locked()
            self._save([today])
        if msg:
            self._warn(msg)
        return usd

    def out_of_credit(self):
        """La API dijo que no hay saldo: avisa una vez cada 6 h."""
        with self._lock:
            last = self._d.get("empty_alert_ts", 0)
            now = datetime.now().timestamp()
            if now - last < 6 * 3600:
                return
            self._d["empty_alert_ts"] = now
            self._save()
        self._warn("🔴 Claude respondió que tu cuenta de Anthropic ya no tiene saldo. La IA no funcionará "
                   "(resúmenes, estados de cuenta, chat) hasta que recargues en "
                   "platform.claude.com/settings/billing. Luego dime el saldo nuevo: /saldo 10")

    def _warn(self, text: str):
        if self.on_warn:
            try:
                self.on_warn(text)
            except Exception as e:
                print(f"[AIUsage] aviso: {e}")
        else:
            print(f"[AIUsage] {text}")

    # ------------------------------------------------------------ saldo
    def set_balance(self, usd: float):
        with self._lock:
            self._d["balance"] = {"usd": float(usd), "set_on": date.today().isoformat(),
                                  "spent_before": self._d["total"], "warned": []}
            self._d.pop("empty_alert_ts", None)
            self._save()

    def set_warn(self, usd: float):
        with self._lock:
            self._d["warn_usd"] = float(usd)
            if self._d.get("balance"):
                self._d["balance"]["warned"] = []
            self._save()

    def remaining(self) -> float | None:
        b = self._d.get("balance")
        if not b:
            return None
        return b["usd"] - (self._d["total"] - b["spent_before"])

    def _check_locked(self) -> str:
        b = self._d.get("balance")
        rem = self.remaining()
        if rem is None:
            return ""
        warn = float(self._d.get("warn_usd") or 0)
        levels = [("low", warn), ("very_low", min(0.5, warn / 2) if warn else 0.5), ("zero", 0.0)]
        # El nivel más grave que ya se cruzó y no se ha avisado (y los menos graves quedan avisados).
        for key, lim in reversed(levels):
            if rem <= lim and key not in b["warned"]:
                b["warned"] += [k for k, l2 in levels if l2 >= lim and k not in b["warned"]]
                rate = self.daily_rate()
                days = f" Al ritmo de la última semana (~{_usd(rate)}/día) alcanza para unos {rem / rate:.0f} días." \
                    if rate > 0 and rem > 0 else ""
                if key == "zero":
                    return ("🔴 Según mi cuenta, tu saldo de Claude ya se acabó (o está por acabarse). "
                            "Recarga en platform.claude.com/settings/billing y dime el nuevo saldo: /saldo 10")
                return (f"🟠 Te queda poco saldo de Claude: unos {_usd(rem)} USD (estimado).{days}\n"
                        "Recarga en platform.claude.com/settings/billing o activa la recarga automática. "
                        "Cuando recargues, dime el saldo nuevo: /saldo 10")
        return ""

    # ------------------------------------------------------------ consultas
    def spent(self, days: int) -> float:
        start = (date.today() - timedelta(days=days - 1)).isoformat()
        return sum(v["usd"] for k, v in self._d["days"].items() if k >= start)

    def month(self) -> float:
        pre = date.today().strftime("%Y-%m")
        return sum(v["usd"] for k, v in self._d["days"].items() if k.startswith(pre))

    def daily_rate(self) -> float:
        """Promedio diario de los últimos 7 días (o de los días que haya)."""
        days = [k for k in self._d["days"]]
        if not days:
            return 0.0
        n = min(7, (date.today() - date.fromisoformat(min(days))).days + 1)
        return self.spent(n) / max(n, 1)

    def by_model_month(self) -> dict:
        pre = date.today().strftime("%Y-%m")
        out = {}
        for k, v in self._d["days"].items():
            if k.startswith(pre):
                for m, u in v.get("models", {}).items():
                    out[m] = out.get(m, 0.0) + u
        return out

    def report(self) -> str:
        today = self._d["days"].get(date.today().isoformat(), {})
        rem = self.remaining()
        b = self._d.get("balance")
        rate = self.daily_rate()
        t = ["💳 Consumo de Claude (estimado con los tokens que usa Nova)"]
        if rem is not None:
            icon = "🟢" if rem > float(self._d.get("warn_usd") or 0) else ("🟠" if rem > 0 else "🔴")
            t.append(f"{icon} Saldo estimado: {_usd(max(rem, 0))} USD (de {_usd(b['usd'])} que pusiste el "
                     f"{b['set_on']})")
            if rate > 0 and rem > 0:
                t.append(f"Al ritmo de la última semana (~{_usd(rate)}/día) te alcanza para unos {rem / rate:.0f} días.")
        else:
            t.append("Aún no sé cuánto saldo tienes. Revísalo en platform.claude.com/settings/billing y dímelo: "
                     "/saldo 10")
        t.append(f"Gastado: hoy {_usd(today.get('usd', 0.0))} ({today.get('calls', 0)} llamadas) · "
                 f"7 días {_usd(self.spent(7))} · este mes {_usd(self.month())}")
        models = self.by_model_month()
        if models:
            t.append("Este mes por modelo: " + " · ".join(f"{m} {_usd(u)}" for m, u in
                                                            sorted(models.items(), key=lambda x: -x[1])))
        t.append(f"Te aviso cuando queden menos de {_usd(float(self._d.get('warn_usd') or 0))} "
                 "(cámbialo con /saldo aviso 3).")
        t.append("Si usas la misma cuenta de Anthropic en otras apps, ese gasto no lo veo: actualiza el saldo "
                 "real de vez en cuando con /saldo 10.")
        return "\n".join(t)

    def oneliner(self) -> str:
        rem = self.remaining()
        today = self._d["days"].get(date.today().isoformat(), {}).get("usd", 0.0)
        return (f"Claude: hoy {_usd(today)}, mes {_usd(self.month())}"
                + (f", saldo estimado {_usd(max(rem, 0))}" if rem is not None else ""))


TRACKER = UsageTracker()
