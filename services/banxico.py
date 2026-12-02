"""
services/banxico.py
-------------------
Datos oficiales del Banco de México (API SIE):
  - CETES 28 días  -> tasa libre de riesgo (CAPM, Sharpe, frontera eficiente).
  - INPC           -> inflación anual de México (¿le ganas a la inflación?).

Necesita BANXICO_TOKEN en el .env (gratis, se pide en
https://www.banxico.org.mx/SieAPIRest/service/v1/token). Sin token, Nova sigue
funcionando y marca esas métricas como pendientes.
Los datos se guardan en caché 12 h (data/banxico_cache.json).
"""

import json
import threading
import time
from datetime import date, datetime, timedelta

import requests

from config import settings

_URL = "https://www.banxico.org.mx/SieAPIRest/service/v1/series/{ids}/datos/{start}/{end}"
_CACHE = settings.DATA_DIR / "banxico_cache.json"
_TTL = 12 * 3600

# Series del SIE (se prueban en orden hasta que una responda).
CETES28_SERIES = ["SF43936", "SF282"]
INPC_SERIES = ["SP1"]


class BanxicoError(Exception):
    pass


class Banxico:
    def __init__(self, token: str | None = None):
        self.token = (token if token is not None else settings.BANXICO_TOKEN).strip()
        self._lock = threading.Lock()
        self.last_error = ""
        try:
            self._cache = json.loads(_CACHE.read_text(encoding="utf-8"))
        except Exception:
            self._cache = {}

    @property
    def available(self) -> bool:
        return bool(self.token)

    def _series(self, ids: list[str], start: date, end: date) -> list[tuple[date, float]]:
        key = f"{','.join(ids)}:{start}:{end}"
        hit = self._cache.get(key)
        if hit and time.time() - hit["ts"] < _TTL:
            return [(date.fromisoformat(d), v) for d, v in hit["data"]]
        if not self.token:
            raise BanxicoError("Falta BANXICO_TOKEN en el .env")
        last = None
        for sid in ids:
            try:
                r = requests.get(_URL.format(ids=sid, start=start.isoformat(), end=end.isoformat()),
                                 headers={"Bmx-Token": self.token, "Accept": "application/json"}, timeout=20)
                if r.status_code == 401:
                    raise BanxicoError("Banxico rechazó el token (401). Revisa BANXICO_TOKEN.")
                r.raise_for_status()
                datos = (((r.json().get("bmx") or {}).get("series") or [{}])[0].get("datos")) or []
                out = []
                for d in datos:
                    try:
                        val = float(str(d["dato"]).replace(",", ""))
                    except (ValueError, KeyError):
                        continue                   # "N/E" = no existe
                    out.append((datetime.strptime(d["fecha"], "%d/%m/%Y").date(), val))
                if out:
                    with self._lock:
                        self._cache[key] = {"ts": time.time(), "data": [(d.isoformat(), v) for d, v in out]}
                        try:
                            _CACHE.write_text(json.dumps(self._cache), encoding="utf-8")
                        except Exception:
                            pass
                    return out
            except BanxicoError:
                raise
            except Exception as e:
                last = e
        self.last_error = str(last or "sin datos")
        raise BanxicoError(f"No pude leer Banxico: {self.last_error}")

    # ------------------------------------------------------------ datos útiles
    def cetes28(self) -> float:
        """Última tasa de CETES 28 días (% anual)."""
        end = date.today()
        data = self._series(CETES28_SERIES, end - timedelta(days=45), end)
        return data[-1][1]

    def inflation(self) -> dict:
        """Inflación anual (últimos 12 meses) con el INPC: {"annual": 3.9, "month": date}"""
        end = date.today()
        data = self._series(INPC_SERIES, end - timedelta(days=430), end)
        if len(data) < 13:
            raise BanxicoError("INPC insuficiente")
        (_, v0), (d1, v1) = data[-13], data[-1]
        return {"annual": (v1 / v0 - 1) * 100, "month": d1, "inpc": data}

    def inflation_since(self, start: date) -> float | None:
        """Inflación acumulada (%) desde `start` hasta el último INPC publicado."""
        try:
            data = self._series(INPC_SERIES, start - timedelta(days=40), date.today())
        except BanxicoError:
            return None
        base = [v for d, v in data if d <= start] or [data[0][1]]
        return (data[-1][1] / base[-1] - 1) * 100
