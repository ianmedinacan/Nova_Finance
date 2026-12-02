"""
services/watchlist.py
---------------------
Tu lista de acciones a seguir. Se guarda en data/watchlist.json y se
administra desde el chat:
    /agregar NVDA WALMEX.MX
    /quitar NVDA
    /lista
La primera vez se llena con WATCHLIST del .env (si existe).
"""

import json
import threading
from pathlib import Path

from config import settings
from services import db

_PATH: Path = settings.DATA_DIR / "watchlist.json"

# Palabras que no sirven para reconocer a la empresa en un titular.
_NAME_NOISE = {
    "inc", "inc.", "corp", "corp.", "corporation", "co", "co.", "company", "ltd", "plc",
    "s.a.b.", "sab", "s.a.", "de", "c.v.", "cv", "the", "holdings", "holding", "group",
    "grupo", "class", "clase", "serie", "series", "limited", "n.v.", "ag", "se", "sa",
    "b", "a", "l", "o", "y", "and", "&", "com", "platforms", "technologies",
}


def name_terms(symbol: str, name: str) -> list[str]:
    """Términos para detectar la acción en titulares: 'AAPL', 'Apple'..."""
    terms = []
    base = symbol.split(".")[0].upper()
    if len(base) >= 3:
        terms.append(base)
    words = [w.strip(",.") for w in (name or "").split()]
    clean = [w for w in words if w.lower() not in _NAME_NOISE and len(w) >= 3]
    if clean:
        terms.append(clean[0])
        if len(clean) >= 2 and len(clean[0]) < 5:
            terms.append(f"{clean[0]} {clean[1]}")
    return list(dict.fromkeys(terms))


class Watchlist:
    def __init__(self, path: Path = _PATH, seed: list[str] | None = None):
        self._path = path
        self._lock = threading.Lock()
        self._db = db.for_path(path)
        self._items: list[dict] = []
        if not self._db.get_meta("watchlist.init") and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                items = [i for i in data.get("items", []) if i.get("symbol")]
                first = {}
                for i in items:
                    first.setdefault(i["symbol"], i)
                self._items = list(first.values())
                db.migrate(path, "Lista de seguimiento", self._save, len(self._items),
                           lambda: self._db.count("watchlist"))
            except db.MigrationError:
                raise
            except Exception as e:
                print(f"[DB] watchlist.json ilegible, no se migra: {e}")
        if self._db.get_meta("watchlist.init"):
            self._items = [db.merge(r, ("symbol", "name")) | {"name": r["name"] or ""} for r in
                           self._db.rows("SELECT * FROM watchlist WHERE user = ? ORDER BY pos", (db.USER,))]
        else:
            seed = settings.WATCHLIST if seed is None else seed
            self._items = [{"symbol": s.upper(), "name": ""} for s in seed]
            self._save()

    def _save(self):
        seen = set()
        with self._db.tx() as c:
            c.execute("DELETE FROM watchlist WHERE user = ?", (db.USER,))
            for i, it in enumerate(self._items):
                if it["symbol"] in seen:
                    continue
                seen.add(it["symbol"])
                vals, extra = db.split(it, ("symbol", "name"))
                c.execute("INSERT INTO watchlist (user, pos, symbol, name, extra) VALUES (?, ?, ?, ?, ?)",
                          (db.USER, i, *vals, extra))
            self._db.set_meta(c, "watchlist.init", True)

    def items(self) -> list[dict]:
        with self._lock:
            return [dict(i) for i in self._items]

    def symbols(self) -> list[str]:
        return [i["symbol"] for i in self.items()]

    def has(self, symbol: str) -> bool:
        return symbol.upper() in self.symbols()

    def add(self, symbol: str, name: str = "") -> bool:
        symbol = symbol.upper().strip()
        with self._lock:
            if any(i["symbol"] == symbol for i in self._items):
                return False
            self._items.append({"symbol": symbol, "name": name})
            self._save()
            return True

    def set_name(self, symbol: str, name: str):
        with self._lock:
            for i in self._items:
                if i["symbol"] == symbol.upper() and name and not i.get("name"):
                    i["name"] = name
                    self._save()

    def remove(self, symbol: str) -> bool:
        symbol = symbol.upper().strip()
        with self._lock:
            before = len(self._items)
            self._items = [i for i in self._items
                           if i["symbol"] != symbol and i["symbol"].split(".")[0] != symbol]
            if len(self._items) != before:
                self._save()
                return True
            return False

    def match_terms(self) -> dict[str, list[str]]:
        """{símbolo: [términos a buscar en titulares]}"""
        return {i["symbol"]: name_terms(i["symbol"], i.get("name", "")) for i in self.items()}
