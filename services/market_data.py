"""
services/market_data.py
-----------------------
Precios de acciones (gratis, sin clave).

Fuente principal: la API de gráficas de Yahoo Finance (la misma que usa
yfinance por dentro). Si Yahoo bloquea la petición y tienes instalada la
librería yfinance (pip install yfinance), se usa como respaldo.

Símbolos: los de Yahoo Finance.
  EE.UU.: AAPL, NVDA, MSFT, VOO
  BMV:    WALMEX.MX, GFNORTEO.MX, AMXB.MX, FEMSAUBD.MX
  Índices: ^GSPC (S&P 500), ^IXIC (Nasdaq), ^MXX (IPC México)
"""

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import requests

from services.rss import UA

try:  # respaldo opcional
    import yfinance as _yf
except Exception:
    _yf = None


@dataclass
class Bar:
    d: date
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0


@dataclass
class History:
    symbol: str
    name: str
    currency: str
    bars: list[Bar]
    price: float | None          # último precio conocido
    market_time: datetime | None  # hora del último precio (hora del mercado)
    source: str = "yahoo"


class MarketDataError(Exception):
    pass


class MarketData:
    def __init__(self):
        self._s = requests.Session()
        self._s.headers.update({"User-Agent": UA, "Accept": "application/json"})
        self._cache: dict[tuple[str, str], tuple[float, History]] = {}
        self._lock = threading.Lock()
        self.last_error = ""
        self.last_ok = 0.0            # para el monitoreo
        self.consecutive_fail = 0
        self.alt = None               # GoogleFinanceSheet para la BMV (opcional)

    # ------------------------------------------------------------------
    def history(self, symbol: str, range_: str = "1mo", ttl: float = 60) -> History:
        """Velas diarias recientes + último precio. Lanza MarketDataError si falla."""
        symbol = symbol.upper().strip()
        key = (symbol, range_)
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        errors = []
        for fn in (self._yahoo_chart, self._yfinance):
            try:
                h = fn(symbol, range_)
                if h and h.bars:
                    with self._lock:
                        self._cache[key] = (time.time(), h)
                    self.last_ok, self.consecutive_fail = time.time(), 0
                    return h
            except Exception as e:
                msg = str(e)
                if "Max retries" in msg or "ConnectionPool" in msg:
                    msg = "sin conexión con Yahoo"
                errors.append(f"{fn.__name__.strip('_')}: {msg[:90]}")
        self.last_error = "; ".join(errors) or "sin datos"
        if not any("no encontrado" in e for e in errors):
            self.consecutive_fail += 1      # error de conexión (no un símbolo inexistente)
        raise MarketDataError(f"No pude obtener {symbol} ({self.last_error})")

    def quote(self, symbol: str) -> dict:
        """Precio actual y variación del día. Para acciones de la BMV (.MX), si hay hoja de
        Google Finance configurada (self.alt), el precio y el cierre anterior salen de ahí."""
        alt = None
        if self.alt is not None and symbol.upper().endswith(".MX"):
            try:
                alt = self.alt.lookup(symbol)
            except Exception:
                alt = None
        try:
            q = self._yahoo_quote(symbol)
        except MarketDataError:
            if alt:
                return {**alt, "name": symbol.upper(), "yahoo_price": None}
            raise
        if not alt:
            return q
        prev = alt["prev_close"] or q["prev_close"]
        chg = alt["change_pct"] if alt["change_pct"] is not None else (
            (alt["price"] / prev - 1) * 100 if prev else None)
        return {**q, "price": alt["price"], "prev_close": prev, "change_pct": chg,
                "last_date": max(alt["last_date"], q["last_date"]) if alt["market_time"] else q["last_date"],
                "market_time": alt["market_time"] or q["market_time"], "source": "Google Finance",
                "yahoo_price": q["price"]}

    def _yahoo_quote(self, symbol: str) -> dict:
        h = self.history(symbol, "5d")
        bars = h.bars
        price = h.price if h.price is not None else bars[-1].c
        prev = bars[-2].c if len(bars) >= 2 else None
        chg = (price / prev - 1) * 100 if prev else None
        return {"symbol": h.symbol, "name": h.name, "price": price, "prev_close": prev,
                "change_pct": chg, "currency": h.currency, "last_date": bars[-1].d,
                "market_time": h.market_time}

    def resolve(self, symbol: str) -> tuple[str, str] | None:
        """Valida un símbolo. Si 'WALMEX' no existe, prueba 'WALMEX.MX'."""
        symbol = symbol.upper().strip().lstrip("$")
        candidates = [symbol]
        if "." not in symbol and not symbol.startswith("^"):
            candidates.append(symbol + ".MX")
        for cand in candidates:
            try:
                h = self.history(cand, "5d", ttl=300)
                return h.symbol, h.name
            except MarketDataError:
                continue
        return None

    # ------------------------------------------------------------------
    def _yahoo_chart(self, symbol: str, range_: str) -> History:
        last_exc = None
        for host in ("query1", "query2"):
            url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}"
            try:
                r = self._s.get(url, params={"range": range_, "interval": "1d",
                                             "includePrePost": "false"}, timeout=12)
                if r.status_code == 404:
                    raise MarketDataError("símbolo no encontrado")
                if r.status_code != 200:
                    raise MarketDataError(f"HTTP {r.status_code}")
                return parse_yahoo_chart(r.json(), symbol)
            except MarketDataError as e:
                last_exc = e
                if "no encontrado" in str(e):
                    raise
            except Exception as e:
                last_exc = e
        raise MarketDataError(str(last_exc))

    def _yfinance(self, symbol: str, range_: str) -> History:
        if _yf is None:
            raise MarketDataError("yfinance no instalado")
        t = _yf.Ticker(symbol)
        df = t.history(period=range_, interval="1d", auto_adjust=False)
        if df is None or df.empty:
            raise MarketDataError("yfinance sin datos")
        bars = []
        for idx, row in df.iterrows():
            try:
                bars.append(Bar(idx.date(), float(row["Open"]), float(row["High"]),
                                float(row["Low"]), float(row["Close"]), float(row.get("Volume", 0) or 0)))
            except Exception:
                continue
        name, currency = symbol, ""
        try:
            fi = t.fast_info
            currency = fi.get("currency", "") or ""
        except Exception:
            pass
        return History(symbol, name, currency, bars, bars[-1].c if bars else None, None, "yfinance")


def parse_yahoo_chart(data: dict, symbol: str = "") -> History:
    """Convierte la respuesta JSON de Yahoo en un History (función pura, testeable)."""
    chart = (data or {}).get("chart") or {}
    if chart.get("error"):
        desc = (chart["error"] or {}).get("description") or "error de Yahoo"
        raise MarketDataError(desc)
    results = chart.get("result") or []
    if not results:
        raise MarketDataError("respuesta vacía")
    res = results[0]
    meta = res.get("meta") or {}
    off = int(meta.get("gmtoffset") or 0)
    ts = res.get("timestamp") or []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, l, c, v = (q.get(k) or [] for k in ("open", "high", "low", "close", "volume"))
    bars: list[Bar] = []
    for i, t in enumerate(ts):
        try:
            close = c[i]
            if close is None:
                continue
            d = datetime.fromtimestamp(t + off, tz=timezone.utc).date()
            bar = Bar(d, float(o[i] if o[i] is not None else close),
                      float(h[i] if h[i] is not None else close),
                      float(l[i] if l[i] is not None else close),
                      float(close), float(v[i] or 0) if i < len(v) else 0.0)
            if bars and bars[-1].d == d:      # a veces repite el día en curso
                bars[-1] = bar
            else:
                bars.append(bar)
        except (IndexError, TypeError, ValueError):
            continue
    price = meta.get("regularMarketPrice")
    mt = meta.get("regularMarketTime")
    market_time = (datetime.fromtimestamp(mt + off, tz=timezone.utc).replace(tzinfo=None)
                   if mt else None)
    name = meta.get("shortName") or meta.get("longName") or meta.get("symbol") or symbol
    return History(symbol=meta.get("symbol") or symbol, name=name,
                   currency=meta.get("currency") or "", bars=bars,
                   price=float(price) if price is not None else None,
                   market_time=market_time)


# ----------------------------------------------------------------------
#   Cálculos semanales (funciones puras)
# ----------------------------------------------------------------------
def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_stats(bars: list[Bar], week_monday: date) -> dict | None:
    """Resumen de la semana que empieza en week_monday (lun-dom)."""
    week_end = week_monday + timedelta(days=6)
    week = [b for b in bars if week_monday <= b.d <= week_end]
    before = [b for b in bars if b.d < week_monday]
    if not week:
        return None
    prev_close = before[-1].c if before else None
    first, last = week[0], week[-1]
    base = prev_close or first.o
    return {
        "prev_close": prev_close,
        "open": first.o,
        "close": last.c,
        "high": max(b.h for b in week),
        "low": min(b.l for b in week),
        "change_pct": (last.c / base - 1) * 100 if base else None,
        "open_to_close_pct": (last.c / first.o - 1) * 100 if first.o else None,
        "first_day": first.d,
        "last_day": last.d,
        "closes": [b.c for b in week],
        "days": [b.d for b in week],
    }


_SPARK = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float]) -> str:
    vals = [v for v in values if v is not None]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        return _SPARK[3] * len(vals)
    return "".join(_SPARK[int((v - lo) / (hi - lo) * (len(_SPARK) - 1))] for v in vals)
