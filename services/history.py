"""
services/history.py
-------------------
Historial y gráfica de tu portafolio.

  - Cada día hábil después del cierre se guarda una "foto" del valor de cada
    cuenta en data/history.csv (para ver tu valor real a lo largo del tiempo).
  - performance(): rendimiento de tus posiciones ACTUALES en pesos vs S&P 500
    e IPC (también en pesos) para /grafica (ver services/charts.py).
"""

import csv
import threading
from datetime import date, timedelta
from pathlib import Path

from config import settings
from services import db
from services.market_data import MarketDataError

_PATH: Path = settings.DATA_DIR / "history.csv"
_FIELDS = ["date", "account", "currency", "value", "cost", "day", "total_mxn"]



class History:
    """Foto diaria por cuenta. Vive en la tabla portfolio_history (antes data/history.csv)."""

    def __init__(self, path: Path = _PATH):
        self._path = path
        self._lock = threading.Lock()
        self._db = db.for_path(path)
        if self._db.count("portfolio_history") == 0 and path.exists():
            self._migrate(path)

    def _migrate(self, legacy: Path):
        try:
            with open(legacy, newline="", encoding="utf-8") as fh:
                rows = [r for r in csv.DictReader(fh) if r.get("date") and r.get("account")]
        except Exception as e:
            print(f"[DB] history.csv ilegible, no se migra: {e}")
            return
        unique = {(r["date"], r["account"]): r for r in rows}
        db.migrate(legacy, "Historial", lambda: self._write(list(unique.values())), len(unique),
                   lambda: self._db.count("portfolio_history"))

    @staticmethod
    def _f(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None

    def _write(self, rows: list[dict], replace_day: str | None = None):
        with self._db.tx() as c:
            if replace_day:
                c.execute("DELETE FROM portfolio_history WHERE user = ? AND date = ?", (db.USER, replace_day))
            for r in rows:
                c.execute("INSERT OR REPLACE INTO portfolio_history (user, date, account, currency, value, cost, "
                          "day, total_mxn) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (db.USER, r["date"], r["account"], r.get("currency"), self._f(r.get("value")),
                           self._f(r.get("cost")), self._f(r.get("day")), self._f(r.get("total_mxn"))))

    def rows(self) -> list[dict]:
        """Mismo formato que el CSV anterior (texto con 2 decimales)."""
        out = []
        for r in self._db.rows("SELECT * FROM portfolio_history WHERE user = ? ORDER BY date, rowid", (db.USER,)):
            d = {"date": r["date"], "account": r["account"], "currency": r["currency"] or ""}
            for k in ("value", "cost", "day", "total_mxn"):
                d[k] = "" if r[k] is None else f"{r[k]:.2f}"
            out.append(d)
        return out

    def snapshot(self, valuation: dict, day: date | None = None) -> int:
        """Guarda la valuación de hoy (reemplaza si ya había foto de ese día)."""
        day = (day or date.today()).isoformat()
        accounts = valuation.get("accounts") or {}
        if not accounts:
            return 0
        total = valuation["total"]["mxn"]
        rows = [{"date": day, "account": name, "currency": a["currency"],
                 "value": round(a["value"] + (a.get("cash") or 0) + a.get("fixed_value", 0), 2),
                 "cost": round(a["cost"], 2), "day": round(a["day"], 2), "total_mxn": round(total, 2)}
                for name, a in accounts.items()]
        with self._lock:
            self._write(rows, replace_day=day)
        return len(accounts)

    def total_series(self, since: date) -> list[tuple[date, float]]:
        seen = {}
        for r in self.rows():
            d = date.fromisoformat(r["date"])
            if d >= since:
                seen[d] = float(r["total_mxn"])
        return sorted(seen.items())


def _range_for(days: int) -> str:
    return "3mo" if days <= 60 else "6mo" if days <= 150 else "1y" if days <= 330 else "2y"


def _series(market, symbol: str, rng: str) -> tuple[dict[date, float], str]:
    h = market.history(symbol, rng, ttl=600)
    return {b.d: b.c for b in h.bars}, h.currency or ("MXN" if symbol.endswith(".MX") else "USD")


def _ffill(series: dict[date, float], days: list[date]) -> list[float | None]:
    out, last = [], None
    for d in days:
        if d in series:
            last = series[d]
        out.append(last)
    return out


def performance(portfolio, market, days: int = 90) -> dict:
    """Rendimiento % (en pesos) de tus posiciones actuales vs S&P 500 e IPC."""
    start = date.today() - timedelta(days=days)
    rng = _range_for(days)
    usd = _series(market, "MXN=X", rng)[0]                  # pesos por dólar, por día
    qty: dict[str, float] = {}
    for p in portfolio.positions():
        qty[p["symbol"]] = qty.get(p["symbol"], 0) + p["qty"]
    if not qty:
        raise ValueError("sin posiciones")
    prices, missing = {}, []
    for s in qty:
        try:
            prices[s] = _series(market, s, rng)
        except MarketDataError:
            missing.append(s)
    if not prices:
        raise ValueError("sin precios")
    days_idx = sorted({d for ser, _ in prices.values() for d in ser if d >= start})
    usd_ff = _ffill(usd, days_idx)

    def in_mxn(values, cur):
        return [None if v is None or (cur == "USD" and fx is None) else v * (fx if cur == "USD" else 1)
                for v, fx in zip(values, usd_ff)]

    total = [0.0] * len(days_idx)
    complete = [True] * len(days_idx)
    by_symbol = {}
    for s, (ser, cur) in prices.items():
        vals = in_mxn(_ffill(ser, days_idx), cur)
        known = [v for v in vals if v]
        if len(known) >= 2:
            by_symbol[s] = (known[-1] / known[0] - 1) * 100
        for i, v in enumerate(vals):
            if v is None:
                complete[i] = False
            else:
                total[i] += qty[s] * v
    first = next((i for i, ok in enumerate(complete) if ok), None)
    if first is None:
        raise ValueError("historial incompleto")
    days_idx, total = days_idx[first:], total[first:]
    usd_ff = usd_ff[first:]

    def pct(vals):
        base = next((v for v in vals if v), None)
        return [None if v is None or not base else (v / base - 1) * 100 for v in vals]

    out = {"days": days_idx, "portfolio": pct(total), "value": total, "bench": {}, "missing": missing,
           "by_symbol": by_symbol}
    for sym, label in (("^GSPC", "S&P 500"), ("^MXX", "IPC")):
        try:
            ser, cur = _series(market, sym, rng)
            vals = _ffill(ser, days_idx)
            if cur == "USD":
                vals = [None if v is None or fx is None else v * fx for v, fx in zip(vals, usd_ff)]
            out["bench"][label] = pct(vals)
        except MarketDataError:
            continue
    return out
