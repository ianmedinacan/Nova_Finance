"""
services/market_mood.py
-----------------------
"Ánimo" del mercado para el orbe: promedio de la variación del día de tu
lista de acciones. Se actualiza cada 5 min con el mercado abierto y cada
hora fuera de horario.
"""

import threading
from datetime import datetime

from config import settings
from services.market_data import MarketDataError


def market_open_now(now: datetime | None = None) -> bool:
    """BMV y NYSE: aprox. 7:30–15:00 hora del centro de México, lun-vie."""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 7 * 60 + 30 <= minutes <= 15 * 60 + 10


class MoodService:
    def __init__(self, watchlist, market, on_change=None, portfolio=None, fx=None):
        self._watch = watchlist
        self._market = market
        self._portfolio = portfolio
        self._fx = fx
        self._on_change = on_change
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._state = {"avg": None, "n": 0, "updated": None, "items": [], "open": False}

    def start(self):
        if not settings.MARKET_ENABLED:
            return
        threading.Thread(target=self._loop, daemon=True, name="mood").start()

    def stop(self):
        self._stop.set()

    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _loop(self):
        self._stop.wait(8)
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception as e:
                print(f"[Mood] {e}")
            self._stop.wait(300 if market_open_now() else 3600)

    def refresh(self) -> dict:
        """Con portafolio: promedio ponderado por lo que tienes invertido (en pesos).
        Sin portafolio: promedio simple de tu lista."""
        qty = {}
        if self._portfolio is not None and self._portfolio.has_positions():
            for p in self._portfolio.positions():
                qty[p["symbol"]] = qty.get(p["symbol"], 0) + p["qty"]
        symbols = list(qty) if qty else self._watch.symbols()[:25]
        items, weights = [], []
        for s in symbols:
            try:
                q = self._market.quote(s)
            except MarketDataError:
                continue
            if q["change_pct"] is None:
                continue
            items.append((s, round(q["change_pct"], 2)))
            w = 1.0
            if qty and self._fx:
                w = qty[s] * q["price"] * (self._fx.to_mxn(q["currency"] or "MXN") or 0)
            weights.append(w)
        total_w = sum(weights)
        avg = (sum(p * w for (_, p), w in zip(items, weights)) / total_w) if items and total_w else None
        state = {"avg": avg, "n": len(items), "updated": datetime.now().isoformat(timespec="minutes"),
                 "items": items, "open": market_open_now(), "weighted": bool(qty)}
        with self._lock:
            self._state = state
        if self._on_change:
            self._on_change(state)
        return state

    def describe(self) -> str:
        st = self.state()
        if st["avg"] is None:
            return "Aún no tengo datos del día de tu lista."
        mood = "🟢 arriba" if st["avg"] > 0.25 else ("🔴 abajo" if st["avg"] < -0.25 else "⚪ plana")
        who = "Tu portafolio" if st.get("weighted") else "Tu lista"
        lines = [f"{who} va {mood}: {st['avg']:+.2f}% en promedio ({st['n']} acciones, "
                 f"{'mercado abierto' if st['open'] else 'último cierre'}, {st['updated'][-5:]})"]
        for s, p in sorted(st["items"], key=lambda x: -x[1]):
            lines.append(f"  {s:<11}{p:+.2f}%")
        return "\n".join(lines)
