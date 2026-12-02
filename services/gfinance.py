"""
services/gfinance.py
--------------------
Precios de Google Finance para las acciones de la BMV (.MX), gratis y sin clave.

Cómo funciona:
  1. Nova genera un CSV con fórmulas GOOGLEFINANCE (/hojaprecios).
  2. Lo importas a una hoja de Google y la publicas como CSV
     (Archivo → Compartir → Publicar en la web → CSV).
  3. Le pasas el link a Nova: /hojaprecios https://docs.google.com/...output=csv
  4. Para cada acción .MX que esté en la hoja, el precio actual y el cierre anterior
     salen de Google; Yahoo se sigue usando para EE.UU. y para el historial.

Columnas de la hoja: yahoo, google, price, closeyest, changepct (tradetime y currency son
opcionales). La columna "google" se puede editar a mano si Google usa otro símbolo.
Las fórmulas no llevan comillas: toman el atributo del título de la columna
(=GOOGLEFINANCE($B2,D$1)), así sobreviven a la importación del CSV.
"""

import csv
import io
import json
import re
import threading
import time
from datetime import date, datetime

import requests

from config import settings

_STATE = settings.DATA_DIR / "gfinance.json"
_TTL = 120                      # segundos entre lecturas de la hoja
_STALE = 3600                   # si la hoja falla, uso lo último hasta 1 h
HEADER = ["yahoo", "google", "price", "closeyest", "changepct"]
# Google usa otro símbolo que Yahoo para algunas emisoras.
SPECIAL = {"NAFTRAC.MX": "BMV:NAFTRACISHRS"}
_ALLOWED = ("https://docs.google.com/spreadsheets/",)


class SheetError(Exception):
    pass


def google_symbol(yahoo: str) -> str:
    """FUNO11.MX -> BMV:FUNO11 ; ^MXX -> INDEXBMV:ME"""
    s = yahoo.upper().strip()
    if s in SPECIAL:
        return SPECIAL[s]
    if s == "^MXX":
        return "INDEXBMV:ME"
    if s.endswith(".MX"):
        return "BMV:" + s[:-3]
    return s


def parse_number(text: str) -> float | None:
    """Acepta 29.90, 29,90, 1,234.50, 1.234,50, MX$29.90, 0.23%, #N/A."""
    t = re.sub(r"[^\d,.\-]", "", str(text or ""))
    if not t or not re.search(r"\d", t):
        return None
    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")
        else:
            t = t.replace(",", "")
    elif "," in t:
        # "1,234" o "12,345,678" = miles; "29,90" = decimales (configuración regional europea)
        t = t.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", t) else t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def parse_when(text: str) -> datetime | None:
    t = str(text or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    return None


def _currency(text: str) -> str:
    t = str(text or "").strip().upper()
    return t if re.fullmatch(r"[A-Z]{3}", t) else "MXN"      # "#ERROR!", "#N/A", vacío -> MXN


def parse_sheet(text: str) -> dict[str, dict]:
    """CSV publicado -> {"FUNO11.MX": {"price":…, "prev_close":…, …}} (función pura)."""
    if text.lstrip().lower().startswith(("<!doctype", "<html")):
        raise SheetError("El link no es un CSV publicado (Google pidió iniciar sesión). "
                         "Usa Archivo → Compartir → Publicar en la web → formato CSV.")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise SheetError("La hoja está vacía.")
    head = [h.strip().lower() for h in rows[0]]
    if "yahoo" not in head or "price" not in head:
        raise SheetError("La hoja no tiene las columnas de Nova (yahoo, google, price…). "
                         "Vuelve a importar la plantilla de /hojaprecios plantilla.")
    idx = {h: i for i, h in enumerate(head)}

    def cell(r, name):
        i = idx.get(name)
        return r[i] if i is not None and i < len(r) else ""

    out = {}
    for r in rows[1:]:
        sym = cell(r, "yahoo").strip().upper()
        if not sym:
            continue
        price = parse_number(cell(r, "price"))
        prev = parse_number(cell(r, "closeyest"))
        chg = parse_number(cell(r, "changepct"))
        out[sym] = {"symbol": sym, "google": cell(r, "google").strip(), "price": price,
                    "prev_close": prev, "change_pct": chg if chg is not None else
                    ((price / prev - 1) * 100 if price and prev else None),
                    "when": parse_when(cell(r, "tradetime")),
                    "currency": _currency(cell(r, "currency")),
                    "error": "" if price else (cell(r, "price").strip() or "vacío")}
    return out


def normalize_url(url: str) -> str:
    """Acepta el link de 'Publicar en la web' (pubhtml o csv) y lo deja en CSV."""
    url = url.strip().strip("<>")
    if not url.startswith(_ALLOWED):
        raise SheetError("El link debe ser de docs.google.com/spreadsheets (el de «Publicar en la web»).")
    if "/edit" in url and "/pub" not in url:
        raise SheetError("Ese es el link para editar. Usa Archivo → Compartir → Publicar en la web → CSV "
                         "y copia el link que te da.")
    if "pubhtml" in url:
        url = url.replace("pubhtml", "pub")
    if "output=csv" not in url:
        url += ("&" if "?" in url else "?") + "output=csv"
    return url


def template_csv(symbols: list[str]) -> str:
    """CSV con fórmulas para importar a Google Sheets. Sin comillas dentro de las fórmulas:
    el atributo sale del título de la columna (fila 1)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    for i, s in enumerate(symbols, start=2):
        w.writerow([s, google_symbol(s)] + [f"=GOOGLEFINANCE($B{i},{col}$1)" for col in "CDE"])
    return buf.getvalue()


class GoogleFinanceSheet:
    def __init__(self):
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._ts = 0.0
        self._ok_ts = 0.0
        self.last_error = ""
        self.url = settings.GFINANCE_CSV_URL
        try:
            self.url = json.loads(_STATE.read_text(encoding="utf-8")).get("url") or self.url
        except Exception:
            pass
        if self.url:
            try:
                self.url = normalize_url(self.url)
            except SheetError as e:
                self.last_error, self.url = str(e), ""

    @property
    def available(self) -> bool:
        return bool(self.url)

    def set_url(self, url: str) -> dict[str, dict]:
        """Guarda el link (después de probarlo) y devuelve lo que leyó."""
        url = normalize_url(url)
        data = self._download(url)
        with self._lock:
            self.url, self._data, self._ts, self._ok_ts = url, data, time.time(), time.time()
        _STATE.write_text(json.dumps({"url": url}), encoding="utf-8")
        return data

    def disable(self):
        with self._lock:
            self.url, self._data = "", {}
        _STATE.write_text(json.dumps({"url": ""}), encoding="utf-8")

    def _download(self, url: str) -> dict[str, dict]:
        try:
            r = requests.get(url, timeout=15, headers={"User-Agent": "Nova/1.0"})
        except Exception as e:
            raise SheetError(f"No pude descargar la hoja: {e}")
        if r.status_code != 200:
            raise SheetError(f"Google respondió HTTP {r.status_code}. ¿Sigue publicada la hoja?")
        r.encoding = "utf-8"
        return parse_sheet(r.text)

    def rows(self) -> dict[str, dict]:
        """Datos de la hoja (caché de 2 min; si falla, lo último hasta 1 h)."""
        if not self.url:
            return {}
        with self._lock:
            fresh = time.time() - self._ts < _TTL
            data = self._data
        if fresh:
            return data
        try:
            data = self._download(self.url)
            with self._lock:
                self._data, self._ts, self._ok_ts, self.last_error = data, time.time(), time.time(), ""
            return data
        except SheetError as e:
            with self._lock:
                self._ts = time.time()           # no reintentar en cada consulta
                self.last_error = str(e)
                return self._data if time.time() - self._ok_ts < _STALE else {}

    def lookup(self, symbol: str) -> dict | None:
        """Cotización de Google para un símbolo de Yahoo, o None si no está o no tiene precio."""
        row = self.rows().get(symbol.upper())
        if not row or not row["price"]:
            return None
        when = row["when"]
        return {"symbol": symbol.upper(), "price": row["price"], "prev_close": row["prev_close"],
                "change_pct": row["change_pct"], "currency": row["currency"] or "MXN",
                "last_date": when.date() if when else date.today(),
                "market_time": when, "source": "Google Finance"}
