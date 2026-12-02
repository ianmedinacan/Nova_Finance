"""
services/price_alerts.py
------------------------
Alertas de precio: "avísame cuando NVDA baje de 150" o "si AAPL cae 5% en el día".

Formas que entiende /alerta:
  /alerta NVDA < 150          baja a 150 o menos
  /alerta NVDA > 200          sube a 200 o más
  /alerta NVDA 150            adivina: si hoy está arriba de 150, avisa al bajar; si abajo, al subir
  /alerta NVDA baja 150  ·  /alerta NVDA sube 200
  /alerta AAPL < 3500 MXN     en pesos (útil para acciones del SIC que ves en pesos en GBM)
  /alerta NVDA -5%            si cae 5% o más en el día (se repite cada día)
  /alerta NVDA +3%            si sube 3% o más en el día
  /alerta NVDA ±4%            si se mueve 4% en cualquier dirección

Las de precio avisan UNA vez (luego puedes reactivarla con el botón 🔁).
Revisa cada 2 min con el mercado abierto y cada 15 min fuera de horario.
"""

import json
from pathlib import Path
import re
import threading
from datetime import date, datetime

from config import settings
from services import db
from services.market_data import MarketDataError
from services.market_mood import market_open_now

_PATH = settings.DATA_DIR / "price_alerts.json"

_DOWN = {"<", "<=", "baja", "bajar", "baje", "menor", "debajo", "abajo", "cae", "caiga", "below", "under"}
_UP = {">", ">=", "sube", "subir", "suba", "mayor", "encima", "arriba", "above", "over", "supera"}


class AlertParseError(Exception):
    pass


def parse_alert(args: list[str]) -> dict:
    """['NVDA', '<', '150'] -> {"symbol","kind","op","value","currency"}"""
    if not args:
        raise AlertParseError("falta el símbolo")
    text = " ".join(args).replace(",", "")
    m = re.match(r"^\s*\$?([A-Za-z0-9.\-^=]+)\s*(.*)$", text)
    if not m:
        raise AlertParseError("no entendí el símbolo")
    symbol, rest = m.group(1).upper(), m.group(2).strip().lower()
    cur = None
    mc = re.search(r"\b(mxn|usd|pesos?|d[oó]lares?)\b", rest)
    if mc:
        cur = "MXN" if mc.group(1).startswith(("mxn", "peso")) else "USD"
        rest = (rest[:mc.start()] + rest[mc.end():]).strip()
    # Porcentaje diario
    mp = re.search(r"([+\-±]?)\s*(\d+(?:\.\d+)?)\s*%", rest)
    if mp:
        sign, val = mp.group(1), float(mp.group(2))
        words = set(re.findall(r"[a-záéíóú<>=]+", rest))
        if sign == "-" or words & _DOWN:
            op = "<"
        elif sign == "+" or words & _UP:
            op = ">"
        else:
            op = "±"
        return {"symbol": symbol, "kind": "pct", "op": op, "value": val, "currency": None}
    mv = re.search(r"(\d+(?:\.\d+)?)", rest)
    if not mv:
        raise AlertParseError("falta el precio")
    value = float(mv.group(1))
    head = rest[:mv.start()]
    tokens = set(re.findall(r"<=|>=|[<>]|[a-záéíóú]+", head))
    op = "<" if tokens & _DOWN else (">" if tokens & _UP else "auto")
    return {"symbol": symbol, "kind": "price", "op": op, "value": value, "currency": cur}


class PriceAlerts:
    def __init__(self, market, fx, on_trigger=None, path=_PATH):
        self._market = market
        self._fx = fx
        self._on_trigger = on_trigger
        self._path = path
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._alerts: list[dict] = []
        self._next_id = 1
        self._db = db.for_path(path)
        if self._db.count("price_alerts") == 0 and self._db.get_meta("alerts.next_id") is None \
                and Path(path).exists():
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                self._alerts = data.get("alerts", [])
                self._next_id = int(data.get("next_id", 1))
                db.migrate(path, "Alertas de precio", self._save, len(self._alerts),
                           lambda: self._db.count("price_alerts"))
            except db.MigrationError:
                raise
            except Exception as e:
                print(f"[DB] price_alerts.json ilegible, no se migra: {e}")
        self._alerts = [db.loads(r["data"], {}) for r in
                        self._db.rows("SELECT data FROM price_alerts WHERE user = ? ORDER BY id", (db.USER,))]
        self._next_id = int(self._db.get_meta("alerts.next_id", 0) or 0) or \
            (max([a.get("id", 0) for a in self._alerts], default=0) + 1)

    def _save(self):
        with self._db.tx() as c:
            c.execute("DELETE FROM price_alerts WHERE user = ?", (db.USER,))
            for a in self._alerts:
                c.execute("INSERT INTO price_alerts (user, id, symbol, active, data) VALUES (?, ?, ?, ?, ?)",
                          (db.USER, int(a["id"]), a.get("symbol"), 1 if a.get("active") else 0, db.dumps(a)))
            self._db.set_meta(c, "alerts.next_id", self._next_id)

    # ------------------------------------------------------------ gestión
    def add(self, spec: dict) -> tuple[dict, dict]:
        """Valida el símbolo, resuelve 'auto' y guarda. Devuelve (alerta, cotización)."""
        res = self._market.resolve(spec["symbol"])
        if not res:
            raise AlertParseError(f"no encontré {spec['symbol']} en Yahoo (¿BMV? usa .MX)")
        symbol = res[0]
        q = self._market.quote(symbol)
        price = self._in_currency(q, spec.get("currency"))
        op = spec["op"]
        if spec["kind"] == "price":
            if op == "auto":
                op = "<" if price is not None and price > spec["value"] else ">"
        alert = {"id": self._next_id, "symbol": symbol, "name": res[1], "kind": spec["kind"], "op": op,
                 "value": spec["value"], "currency": spec.get("currency") or (q["currency"] if spec["kind"] == "price" else None),
                 "active": True, "created": datetime.now().isoformat(timespec="minutes"),
                 "triggered_at": None, "last_day": None}
        with self._lock:
            self._next_id += 1
            self._alerts.append(alert)
            self._save()
        return alert, q

    def remove(self, alert_id: int) -> bool:
        with self._lock:
            before = len(self._alerts)
            self._alerts = [a for a in self._alerts if a["id"] != alert_id]
            if len(self._alerts) != before:
                self._save()
                return True
            return False

    def remove_symbol(self, symbol: str) -> int:
        symbol = symbol.upper()
        with self._lock:
            before = len(self._alerts)
            self._alerts = [a for a in self._alerts
                            if a["symbol"] != symbol and a["symbol"].split(".")[0] != symbol]
            n = before - len(self._alerts)
            if n:
                self._save()
            return n

    def rearm(self, alert_id: int) -> dict | None:
        with self._lock:
            for a in self._alerts:
                if a["id"] == alert_id:
                    a["active"], a["triggered_at"] = True, None
                    self._save()
                    return dict(a)
        return None

    def active(self) -> list[dict]:
        with self._lock:
            return [dict(a) for a in self._alerts if a["active"]]

    # ------------------------------------------------------------ revisión
    def _in_currency(self, q: dict, currency: str | None) -> float | None:
        if not currency or currency == q["currency"]:
            return q["price"]
        rate = self._fx.rate(q["currency"], currency) if self._fx else None
        return q["price"] * rate if rate else None

    def check(self) -> list[tuple[dict, dict, float]]:
        """Revisa todas las alertas activas. Devuelve las que se dispararon."""
        fired = []
        today = date.today().isoformat()
        quotes: dict[str, dict] = {}
        for a in self.active():
            try:
                q = quotes.get(a["symbol"]) or self._market.quote(a["symbol"])
            except MarketDataError:
                continue
            quotes[a["symbol"]] = q
            if a["kind"] == "price":
                price = self._in_currency(q, a["currency"])
                if price is None:
                    continue
                hit = price <= a["value"] if a["op"] == "<" else price >= a["value"]
                if hit:
                    fired.append((a, q, price))
            else:
                chg = q["change_pct"]
                if chg is None or a["last_day"] == today or str(q["last_date"]) != today:
                    continue           # una vez por día y solo con datos de hoy
                v = a["value"]
                hit = (chg <= -v) if a["op"] == "<" else (chg >= v) if a["op"] == ">" else abs(chg) >= v
                if hit:
                    fired.append((a, q, chg))
        if fired:
            with self._lock:
                for a, _, _ in fired:
                    for x in self._alerts:
                        if x["id"] == a["id"]:
                            if x["kind"] == "price":
                                x["active"] = False
                                x["triggered_at"] = datetime.now().isoformat(timespec="minutes")
                            else:
                                x["last_day"] = today
                self._save()
        return fired

    def start(self):
        if not settings.MARKET_ENABLED:
            return
        threading.Thread(target=self._loop, daemon=True, name="price-alerts").start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(15)
        while not self._stop.is_set():
            try:
                if self.active():
                    for a, q, val in self.check():
                        if self._on_trigger:
                            self._on_trigger(a, q, val)
            except Exception as e:
                print(f"[PriceAlerts] {e}")
            self._stop.wait(120 if market_open_now() else 900)


# ------------------------------------------------------------ textos
def describe(a: dict) -> str:
    if a["kind"] == "pct":
        cond = {"<": f"cae {a['value']:g}% o más en el día", ">": f"sube {a['value']:g}% o más en el día",
                "±": f"se mueve {a['value']:g}% en el día"}[a["op"]]
    else:
        cond = f"{'baja a' if a['op'] == '<' else 'sube a'} {a['value']:,.2f} {a.get('currency') or ''}".strip()
    return f"#{a['id']} {a['symbol']}: {cond}"


def trigger_text(a: dict, q: dict, val: float) -> str:
    day = f" (hoy {q['change_pct']:+.1f}%)" if q.get("change_pct") is not None else ""
    if a["kind"] == "pct":
        word = "subió" if val > 0 else "cayó"
        return (f"🔔 {a['symbol']} {word} {abs(val):.1f}% hoy: está en {q['price']:,.2f} {q['currency']}.\n"
                f"Tu alerta: {describe(a).split(': ', 1)[1]}")
    word = "bajó" if a["op"] == "<" else "subió"
    cur = a.get("currency") or q["currency"]
    extra = f" ({q['price']:,.2f} {q['currency']})" if cur != q["currency"] else ""
    return (f"🔔 {a['symbol']} {word} a {val:,.2f} {cur}{extra}{day}.\n"
            f"Tu alerta: {'≤' if a['op'] == '<' else '≥'} {a['value']:,.2f} {cur}")


def when_phrase(a: dict) -> str:
    """'baje a 140.00 USD' / 'caiga 5% o más en el día' (para confirmar la alerta)."""
    cond = describe(a).split(": ", 1)[1]
    for ind, subj in (("baja a", "baje a"), ("sube a", "suba a"), ("cae ", "caiga "), ("sube ", "suba "),
                      ("se mueve", "se mueva")):
        if cond.startswith(ind):
            return subj + cond[len(ind):]
    return cond
