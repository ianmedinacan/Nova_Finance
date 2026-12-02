"""
services/ledger.py
------------------
Bitácora de movimientos y cortes de tus cuentas, para medir el rendimiento REAL:

  - movements: depósitos, retiros, compras, ventas, dividendos, distribuciones de FIBRAs,
    reembolsos de capital, intereses, impuestos y comisiones (de los estados de cuenta o a mano).
  - periods:   un registro por estado de cuenta (valor al inicio y al cierre del periodo).
  - monthly:   la tabla de rendimiento mensual que trae el estado (GBM la trae del año completo).
  - realized:  ganancia/pérdida fiscal realizada acumulada del año (constancia de capitales).

Mandar el mismo estado de cuenta dos veces no duplica nada: cada movimiento tiene una llave
(cuenta, fecha, tipo, folio, monto, emisora).
"""

import json
import threading
from datetime import date
from pathlib import Path

from config import settings
from services import db

_PATH = settings.DATA_DIR / "ledger.json"
FLOW_TYPES = ("deposit", "withdrawal")
INCOME_TYPES = ("dividend", "distribution", "capital_return", "interest")


def mov_key(account: str, m: dict) -> str:
    return "|".join([account, m["date"], m["type"], m.get("folio") or "", f"{m['amount']:.2f}",
                     m.get("symbol") or ""])


_MOV = ("account", "date", "type", "symbol", "qty", "price", "amount", "commission", "tax", "folio",
        "description", "currency", "source")
_PER = ("account", "currency", "start", "end", "value_start", "value_end", "cash_in", "cash_out",
        "securities_in", "securities_out")
_MON = ("start", "end", "gain", "pct", "currency", "as_of")
_TABLES = ("movements", "statement_periods", "monthly_returns", "realized_gains")
GROUPS = {"type": "type", "symbol": "symbol", "account": "account", "date": "date",
          "month": "substr(date, 1, 7)", "year": "substr(date, 1, 4)"}


def _q(cols) -> str:
    return ", ".join(f'"{c}"' for c in cols)


def _marks(n: int) -> str:
    return ", ".join("?" * n)


class Ledger:
    """La bitácora vive en SQLite (movements, statement_periods, monthly_returns, realized_gains).

    No se carga en memoria: cada consulta pregunta a la base solo lo que necesita, y cada alta
    escribe solo lo nuevo (antes se reescribía la bitácora completa en cada estado de cuenta)."""

    def __init__(self, path=_PATH):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._db = db.for_path(self._path)
        if self._empty() and self._path.exists():
            self._migrate()

    def _empty(self) -> bool:
        return not any(self._db.count(t) for t in _TABLES)

    # ------------------------------------------------------------ escritura
    @staticmethod
    def _put_mov(c, key: str, m: dict, replace: bool = False) -> bool:
        vals, extra = db.split(m, _MOV)
        verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
        cur = c.execute(f"{verb} INTO movements (user, key, {_q(_MOV)}, extra) VALUES (?, ?, {_marks(len(_MOV))}, ?)",
                        (db.USER, key, *vals, extra))
        return cur.rowcount > 0

    @staticmethod
    def _put_period(c, p: dict):
        vals, extra = db.split(p, _PER)
        c.execute(f"INSERT OR REPLACE INTO statement_periods (user, {_q(_PER)}, extra) VALUES "
                  f"(?, {_marks(len(_PER))}, ?)", (db.USER, *vals, extra))

    @staticmethod
    def _put_month(c, account: str, r: dict):
        vals, extra = db.split(r, _MON)
        c.execute(f"INSERT OR REPLACE INTO monthly_returns (user, account, {_q(_MON)}, extra) "
                  f"VALUES (?, ?, {_marks(len(_MON))}, ?)", (db.USER, account, *vals, extra))

    @staticmethod
    def _put_realized(c, account: str, year: str, r: dict):
        c.execute("INSERT OR REPLACE INTO realized_gains (user, account, year, value, as_of, currency) "
                  "VALUES (?, ?, ?, ?, ?, ?)", (db.USER, account, str(year), r.get("value"), r.get("as_of"),
                                                r.get("currency")))

    def _bulk_write(self, d: dict):
        """Solo para migrar ledger.json (formato de la v9.0)."""
        with self._db.tx() as c:
            for k, m in (d.get("movements") or {}).items():
                self._put_mov(c, k, m, replace=True)
            for p in (d.get("periods") or {}).values():
                self._put_period(c, p)
            for name, months in (d.get("monthly") or {}).items():
                for r in months.values():
                    self._put_month(c, name, r)
            for name, yrs in (d.get("realized") or {}).items():
                for yr, r in yrs.items():
                    self._put_realized(c, name, yr, r)

    def _migrate(self):
        try:
            old = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[DB] ledger.json ilegible, no se migra: {e}")
            return
        n = (len(old.get("movements") or {}) + len(old.get("periods") or {})
             + sum(len(m) for m in (old.get("monthly") or {}).values())
             + sum(len(y) for y in (old.get("realized") or {}).values()))
        db.migrate(self._path, "Bitácora de movimientos", lambda: self._bulk_write(old), n,
                   lambda: sum(self._db.count(t) for t in _TABLES))

    def add_statement(self, acct: dict) -> dict:
        """acct = cuenta ya limpia de statement_parser. Escribe solo lo nuevo, en una transacción."""
        name, cur = acct["label"], acct["currency"]
        new_movs = 0
        per = acct.get("period") or {}
        summ = acct.get("summary") or {}
        end = per.get("end") or acct.get("as_of") or ""
        new_period = False
        with self._lock, self._db.tx() as c:
            for m in acct.get("movements") or []:
                if self._put_mov(c, mov_key(name, m), {**m, "account": name,
                                                       "currency": m.get("currency") or cur, "source": "estado"}):
                    new_movs += 1
            if per.get("start") and per.get("end") and (summ.get("value_start") is not None
                                                        or summ.get("value_end") is not None):
                new_period = c.execute('SELECT 1 FROM statement_periods WHERE user = ? AND account = ? AND start = ? '
                                       'AND "end" = ?', (db.USER, name, per["start"], per["end"])).fetchone() is None
                self._put_period(c, {"account": name, "currency": cur, "start": per["start"], "end": per["end"],
                                     **summ})
            for r in acct.get("monthly_returns") or []:
                prev = c.execute('SELECT as_of FROM monthly_returns WHERE user = ? AND account = ? AND start = ? '
                                 'AND "end" = ?', (db.USER, name, r["start"], r["end"])).fetchone()
                # El estado más reciente manda (GBM puede ajustar cifras de meses anteriores).
                if prev is None or (per.get("end") or "") >= (prev[0] or ""):
                    self._put_month(c, name, {**r, "currency": cur, "as_of": end})
            rg = acct.get("realized_gain_ytd")
            if rg is not None and end:
                prev = c.execute("SELECT as_of FROM realized_gains WHERE user = ? AND account = ? AND year = ?",
                                 (db.USER, name, end[:4])).fetchone()
                if prev is None or end >= (prev[0] or ""):
                    self._put_realized(c, name, end[:4], {"value": rg, "as_of": end, "currency": cur})
        return {"movements": new_movs, "period": new_period}

    def add_manual(self, account: str, mtype: str, amount: float, day: date, currency: str = "MXN",
                   note: str = "") -> str:
        with self._lock:
            n = self._db.one("SELECT COUNT(*) FROM movements WHERE user = ?", (db.USER,)) or 0
            m = {"date": day.isoformat(), "type": mtype, "symbol": "", "qty": 0.0, "price": 0.0,
                 "amount": abs(float(amount)), "commission": 0.0, "tax": 0.0,
                 "folio": f"manual-{n + 1}", "description": note or "a mano", "currency": currency}
            k = mov_key(account, m)
            with self._db.tx() as c:
                self._put_mov(c, k, {**m, "account": account, "source": "manual"}, replace=True)
        return k

    def remove_manual(self, index_from_end: int = 1) -> dict | None:
        """Borra el n-ésimo movimiento manual más reciente (1 = el último)."""
        if index_from_end < 1:
            return None
        with self._lock:
            rows = self._db.rows("SELECT * FROM movements WHERE user = ? AND source = 'manual' "
                                 "ORDER BY date DESC, rowid DESC LIMIT 1 OFFSET ?", (db.USER, index_from_end - 1))
            if not rows:
                return None
            with self._db.tx() as c:
                c.execute("DELETE FROM movements WHERE user = ? AND key = ?", (db.USER, rows[0]["key"]))
            return db.merge(rows[0], _MOV)

    def remove_account(self, account: str):
        with self._lock, self._db.tx() as c:
            for t in _TABLES:
                c.execute(f"DELETE FROM {t} WHERE user = ? AND account = ?", (db.USER, account))

    # ------------------------------------------------------------ consultas (SQL)
    def has_data(self) -> bool:
        return any(self._db.one(f"SELECT 1 FROM {t} WHERE user = ? LIMIT 1", (db.USER,))
                   for t in ("movements", "statement_periods", "monthly_returns"))

    def accounts(self) -> list[str]:
        return [r[0] for r in self._db.rows(
            "SELECT account FROM movements WHERE user = ? UNION SELECT account FROM statement_periods WHERE user = ? "
            "UNION SELECT account FROM monthly_returns WHERE user = ? ORDER BY 1", (db.USER,) * 3) if r[0]]

    @staticmethod
    def _where(account=None, types=None, since="", until="", symbol=None) -> tuple[str, list]:
        sql, params = ["user = ?"], [db.USER]
        if account is not None:
            sql.append("account = ?")
            params.append(account)
        if types is not None:
            types = [types] if isinstance(types, str) else list(types)
            if not types:
                return "0", []
            sql.append(f"type IN ({_marks(len(types))})")
            params += types
        if since:
            sql.append("date >= ?")
            params.append(since)
        if until:
            sql.append("date <= ?")
            params.append(until)
        if symbol:
            sql.append("upper(symbol) LIKE ?")
            params.append(symbol.upper().split(".")[0] + "%")
        return " AND ".join(sql), params

    def movements(self, account: str | None = None, types=None, since: str = "", until: str = "",
                  symbol: str | None = None, limit: int | None = None) -> list[dict]:
        """Ordenados por fecha. limit=N → solo los N más recientes (sin leer el resto)."""
        where, params = self._where(account, types, since, until, symbol)
        if limit:
            rows = self._db.rows(f"SELECT * FROM (SELECT rowid AS rid, * FROM movements WHERE {where} ORDER BY date DESC, "
                                 f"type DESC, rowid DESC LIMIT ?) ORDER BY date, type, rid", (*params, int(limit)))
        else:
            rows = self._db.rows(f"SELECT * FROM movements WHERE {where} ORDER BY date, type, rowid", params)
        return [db.merge(r, _MOV) for r in rows]

    def count(self, **kw) -> int:
        where, params = self._where(**kw)
        return self._db.one(f"SELECT COUNT(*) FROM movements WHERE {where}", params) or 0

    def totals(self, types=None, symbol: str | None = None, account: str | None = None, since: str = "",
               until: str = "", by=("type",)) -> list[dict]:
        """Sumas agrupadas, calculadas por la base: [{grupo..., currency, n, amount, tax, commission}].
        by: cualquiera de type, symbol, account, date, month, year. Siempre separa por moneda (no mezcla MXN y USD)."""
        by = [b for b in (by or []) if b in GROUPS]
        where, params = self._where(account, types, since, until, symbol)
        cols = [f"{GROUPS[b]} AS {b}" for b in by]
        group = ", ".join([GROUPS[b] for b in by] + ["currency"])
        rows = self._db.rows(
            f"SELECT {', '.join(cols + ['currency'])}, COUNT(*) AS n, ROUND(SUM(amount), 2) AS amount, "
            f"ROUND(SUM(COALESCE(tax, 0)), 2) AS tax, ROUND(SUM(COALESCE(commission, 0)), 2) AS commission "
            f"FROM movements WHERE {where} GROUP BY {group} ORDER BY {group}", params)
        return [dict(r) for r in rows]

    def periods(self, account: str | None = None) -> list[dict]:
        where, params = ("user = ?", [db.USER]) if account is None else ("user = ? AND account = ?", [db.USER, account])
        return [db.merge(r, _PER) for r in
                self._db.rows(f"SELECT * FROM statement_periods WHERE {where} ORDER BY start", params)]

    def monthly(self, account: str | None = None) -> list[dict]:
        where, params = ("user = ?", [db.USER]) if account is None else ("user = ? AND account = ?", [db.USER, account])
        return [db.merge(r, _MON) | {"account": r["account"]} for r in
                self._db.rows(f"SELECT * FROM monthly_returns WHERE {where} ORDER BY start", params)]

    def realized(self, year: int) -> dict[str, dict]:
        return {r["account"]: {"value": r["value"], "as_of": r["as_of"] or "", "currency": r["currency"]}
                for r in self._db.rows("SELECT * FROM realized_gains WHERE user = ? AND year = ?",
                                       (db.USER, str(year)))}

    def snapshot(self) -> dict:
        """Toda la bitácora en el formato de la v9.0 (para exportar o comparar)."""
        out = {"movements": {}, "periods": {}, "monthly": {}, "realized": {}}
        for r in self._db.rows("SELECT * FROM movements WHERE user = ?", (db.USER,)):
            out["movements"][r["key"]] = db.merge(r, _MOV)
        for p in self.periods():
            out["periods"][f"{p['account']}|{p['start']}|{p['end']}"] = p
        for r in self._db.rows("SELECT * FROM monthly_returns WHERE user = ?", (db.USER,)):
            out["monthly"].setdefault(r["account"], {})[f"{r['start']}|{r['end']}"] = db.merge(r, _MON)
        for r in self._db.rows("SELECT * FROM realized_gains WHERE user = ?", (db.USER,)):
            out["realized"].setdefault(r["account"], {})[r["year"]] = {
                "value": r["value"], "as_of": r["as_of"] or "", "currency": r["currency"]}
        return out
