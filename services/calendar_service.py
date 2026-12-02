"""
services/calendar_service.py
----------------------------
Calendario de TUS acciones (portafolio + lista):
  - Fechas de reporte de resultados (te aviso la tarde anterior).
  - Dividendos: lo pagado en 12 meses, ingreso anual estimado por cuenta y
    próximas fechas ex-dividendo / pago.
  - Sector y tipo (para la revisión de riesgo).

Los datos vienen de Yahoo vía la librería yfinance (se guardan en caché
12 horas en data/calendar_cache.json para no consultarlos a cada rato).
"""

import json
import threading
import time
from datetime import date, datetime, timedelta

from config import settings

try:
    import yfinance as yf
except Exception:
    yf = None

_CACHE = settings.DATA_DIR / "calendar_cache.json"
_TTL = 12 * 3600
_META_TTL = 7 * 86400

_DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
_MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def fdate(d: date) -> str:
    return f"{_DIAS[d.weekday()]} {d.day} {_MESES[d.month - 1]}"


def next_trading_day(d: date) -> date:
    n = d + timedelta(days=1)
    while n.weekday() >= 5:
        n += timedelta(days=1)
    return n


def _to_date(x) -> date | None:
    if x is None:
        return None
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    try:
        if hasattr(x, "date"):
            return x.date()
        return datetime.fromisoformat(str(x)[:10]).date()
    except Exception:
        return None


class CalendarService:
    def __init__(self, portfolio, watchlist, fx=None):
        self._pf = portfolio
        self._watch = watchlist
        self._fx = fx
        self._lock = threading.Lock()
        try:
            self._cache = json.loads(_CACHE.read_text(encoding="utf-8"))
        except Exception:
            self._cache = {}

    @property
    def available(self) -> bool:
        return yf is not None

    def _save(self):
        try:
            _CACHE.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def symbols(self) -> list[str]:
        syms = list(self._pf.symbols()) if self._pf else []
        for s in self._watch.symbols():
            if s not in syms:
                syms.append(s)
        return [s for s in syms if not s.startswith("^") and not s.endswith("=X")]

    # ------------------------------------------------------------ datos
    def info(self, symbol: str, force: bool = False) -> dict:
        """{"earnings": [iso], "ex_div": iso, "pay_div": iso, "divs_12m": float, "last_div": [iso, amt],
            "sector": str, "type": str, "currency": str}"""
        now = time.time()
        with self._lock:
            hit = self._cache.get(symbol)
        if hit and not force and now - hit.get("_ts", 0) < _TTL:
            return hit
        if yf is None:
            return hit or {}
        data = dict(hit or {})
        try:
            t = yf.Ticker(symbol)
            cal = t.calendar
            if isinstance(cal, dict):
                ed = cal.get("Earnings Date") or []
                if not isinstance(ed, (list, tuple)):
                    ed = [ed]
                data["earnings"] = sorted({d.isoformat() for d in map(_to_date, ed) if d})
                ex, pay = _to_date(cal.get("Ex-Dividend Date")), _to_date(cal.get("Dividend Date"))
                data["ex_div"] = ex.isoformat() if ex else None
                data["pay_div"] = pay.isoformat() if pay else None
            divs = t.dividends
            if divs is not None and len(divs):
                cutoff = datetime.now().astimezone() - timedelta(days=365)
                recent = [(idx, float(v)) for idx, v in divs.items()
                          if (idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx) >= cutoff]
                data["divs_12m"] = round(sum(v for _, v in recent), 6)
                last_idx, last_v = list(divs.items())[-1]
                data["last_div"] = [_to_date(last_idx).isoformat(), float(last_v)]
            else:
                data.setdefault("divs_12m", 0.0)
            if force or now - data.get("_meta_ts", 0) > _META_TTL:
                inf = t.get_info() or {}
                data["sector"] = inf.get("sector") or ""
                data["type"] = inf.get("quoteType") or ""
                data["currency"] = inf.get("currency") or data.get("currency", "")
                data["_meta_ts"] = now
        except Exception as e:
            print(f"[Calendar] {symbol}: {e}")
            if hit:
                return hit
        data["_ts"] = now
        with self._lock:
            self._cache[symbol] = data
            self._save()
        return data

    def upcoming(self, days: int = 14, start: date | None = None) -> list[dict]:
        """Eventos de tus acciones entre hoy y hoy+days."""
        start = start or date.today()
        end = start + timedelta(days=days)
        held = set(self._pf.symbols()) if self._pf else set()
        out = []
        for s in self.symbols():
            inf = self.info(s)
            for e in inf.get("earnings") or []:
                d = _to_date(e)
                if d and start <= d <= end:
                    out.append({"date": d, "symbol": s, "kind": "resultados", "held": s in held})
            for key, kind in (("ex_div", "ex-dividendo"), ("pay_div", "pago de dividendo")):
                d = _to_date(inf.get(key))
                if d and start <= d <= end:
                    out.append({"date": d, "symbol": s, "kind": kind, "held": s in held})
        out.sort(key=lambda e: (e["date"], e["symbol"]))
        return out

    def earnings_on(self, day: date) -> list[str]:
        return [e["symbol"] for e in self.upcoming(days=(day - date.today()).days + 1)
                if e["kind"] == "resultados" and e["date"] == day]

    # ------------------------------------------------------------ textos
    def calendar_text(self, days: int = 21) -> str:
        if yf is None:
            return "Para el calendario necesito la librería yfinance (pip install yfinance)."
        ev = self.upcoming(days)
        if not ev:
            return f"No encontré reportes ni dividendos de tus acciones en los próximos {days} días."
        lines = [f"📅 Próximos {days} días (tus acciones):"]
        for e in ev:
            icon = "📊" if e["kind"] == "resultados" else "💵"
            star = "" if e["held"] else " (en tu lista)"
            lines.append(f"{icon} {fdate(e['date'])} — {e['symbol']}: {e['kind']}{star}")
        lines.append("(Fechas de Yahoo; las de resultados a veces son estimadas.)")
        return "\n".join(lines)

    def dividends(self) -> dict:
        """Ingreso estimado por cuenta con lo pagado en los últimos 12 meses."""
        accounts: dict[str, dict] = {}
        for p in self._pf.positions():
            inf = self.info(p["symbol"])
            per_share = inf.get("divs_12m") or 0.0
            acct = p.get("account") or "Sin cuenta"
            cur = self._pf.account_currency(acct)
            a = accounts.setdefault(acct, {"currency": cur, "rows": [], "total": 0.0})
            if per_share <= 0:
                continue
            q_cur = inf.get("currency") or ("MXN" if p["symbol"].endswith(".MX") else "USD")
            rate = self._fx.rate(q_cur, cur) if self._fx else 1.0
            if rate is None:
                continue
            amount = p["qty"] * per_share * rate
            a["total"] += amount
            a["rows"].append({"symbol": p["symbol"], "per_share": per_share, "q_cur": q_cur,
                              "amount": amount, "ex_div": inf.get("ex_div"), "pay_div": inf.get("pay_div"),
                              "last_div": inf.get("last_div")})
        for a in accounts.values():
            a["rows"].sort(key=lambda r: -r["amount"])
        return accounts

    def dividends_text(self) -> str:
        if yf is None:
            return "Para dividendos necesito la librería yfinance (pip install yfinance)."
        if not self._pf.has_positions():
            return "Primero carga tu portafolio (mándame tu estado de cuenta)."
        from services.portfolio import money
        accts = self.dividends()
        lines = ["💵 Dividendos (lo pagado en los últimos 12 meses × lo que tienes hoy):"]
        any_div = False
        for name, a in accts.items():
            cur = a["currency"]
            if not a["rows"]:
                lines.append(f"\n🏦 {name}: sin dividendos en 12 meses.")
                continue
            any_div = True
            lines.append(f"\n🏦 {name} — ≈ {money(a['total'], cur)} al año (≈ {money(a['total'] / 12, cur)} al mes)")
            for r in a["rows"]:
                nxt = ""
                if r["ex_div"] and _to_date(r["ex_div"]) >= date.today():
                    nxt = f" · próximo ex-div {fdate(_to_date(r['ex_div']))}"
                lines.append(f"• {r['symbol']}: {money(r['amount'], cur)}/año "
                             f"({r['per_share']:.4g} {r['q_cur']} por título){nxt}")
        if any_div:
            lines.append("\n(Estimado bruto, antes de impuestos/retenciones. Los dividendos pueden cambiar.)")
        return "\n".join(lines)
