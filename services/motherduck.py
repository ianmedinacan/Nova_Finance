"""
services/motherduck.py
----------------------
Copia diaria de la base de Nova (data/nova.db) a MotherDuck, para analizarla con SQL desde donde sea.

  - Nova sigue trabajando con SQLite local (rápido, sin internet). MotherDuck es solo una copia.
  - Cada noche: foto consistente de nova.db → tablas en memoria de DuckDB → CREATE OR REPLACE TABLE
    en la base MOTHERDUCK_DB (por defecto "nova"). Todo en una transacción: o se actualiza todo o nada.
  - Las fechas llegan como DATE/TIMESTAMP para que se puedan agrupar directo en SQL.
  - Solo toca la base "nova": no lee ni modifica tus otras bases de MotherDuck.
  - Gasto: unos segundos de cómputo al día (el plan Lite trae 10 h al mes).
"""

import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from config import settings
from services import db

# news_seen es interna (evitar duplicados): no aporta nada para analizar.
SKIP = {"news_seen"}
DATE_COLS = {"date", "start", "end", "as_of", "maturity", "set_on"}
TS_COLS = {"published", "logged_at", "updated"}
TYPE_MAP = {"TEXT": "VARCHAR", "REAL": "DOUBLE", "INTEGER": "BIGINT"}


class MotherDuckError(Exception):
    pass


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class MotherDuckSync:
    def __init__(self, base: db.DB | None = None, token: str | None = None, database: str | None = None,
                 target: str | None = None):
        """target: "md:" (MotherDuck) o la ruta de un archivo .duckdb (pruebas)."""
        self.base = base or db.main_db()
        self.token = settings.MOTHERDUCK_TOKEN if token is None else token
        self.database = (database or settings.MOTHERDUCK_DB or "nova").strip()
        self.target = target or "md:"
        self._lock = threading.Lock()

    def configured(self) -> bool:
        return bool(self.token) or not self.target.startswith("md:")

    def last(self) -> dict | None:
        return self.base.get_meta("md.last")

    # ------------------------------------------------------------ copia
    def _snapshot(self) -> tuple[dict, dict]:
        """Lee todas las tablas desde una copia consistente (aunque Nova esté escribiendo)."""
        tmp = Path(tempfile.mkdtemp()) / "nova_snapshot.db"
        try:
            self.base.backup_to(tmp)
            c = sqlite3.connect(tmp)
            try:
                tables, data = {}, {}
                names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                                  "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                for t in names:
                    if t in SKIP:
                        continue
                    cols = [(r[1], (r[2] or "TEXT").upper()) for r in c.execute(f"PRAGMA table_info({_q(t)})")]
                    tables[t] = cols
                    data[t] = c.execute(f"SELECT {', '.join(_q(n) for n, _ in cols)} FROM {_q(t)}").fetchall()
                return tables, data
            finally:
                c.close()
        finally:
            for f in tmp.parent.glob("*"):
                f.unlink(missing_ok=True)
            tmp.parent.rmdir()

    @staticmethod
    def _select(cols) -> str:
        out = []
        for name, _typ in cols:
            q = _q(name)
            if name in DATE_COLS:
                out.append(f"TRY_CAST(NULLIF({q}, '') AS DATE) AS {q}")
            elif name in TS_COLS:
                out.append(f"TRY_CAST(NULLIF({q}, '') AS TIMESTAMPTZ) AS {q}")
            else:
                out.append(q)
        return ", ".join(out)

    def run(self) -> dict:
        """Hace la copia. Devuelve {"tables", "rows", "seconds"}; lanza MotherDuckError si falla."""
        if not self.configured():
            raise MotherDuckError("falta MOTHERDUCK_TOKEN en el .env")
        if not self._lock.acquire(blocking=False):
            raise MotherDuckError("ya hay una copia en curso")
        t0 = time.time()
        try:
            try:
                import duckdb
            except ImportError:
                raise MotherDuckError("falta el paquete duckdb (vuelve a construir el contenedor)")
            tables, data = self._snapshot()
            con = duckdb.connect(":memory:", config={"memory_limit": "256MB", "threads": 1})
            try:
                for t, cols in tables.items():
                    con.execute(f"CREATE TABLE {_q(t)} ({', '.join(f'{_q(n)} {TYPE_MAP.get(ty, 'VARCHAR')}' for n, ty in cols)})")
                    if data[t]:
                        con.executemany(f"INSERT INTO {_q(t)} VALUES ({', '.join('?' * len(cols))})", data[t])
                dbq = _q(self.database)
                if self.target.startswith("md:"):
                    os.environ["motherduck_token"] = self.token     # así el token no va en el texto SQL
                    con.execute("ATTACH 'md:'")
                    con.execute(f"CREATE DATABASE IF NOT EXISTS {dbq}")
                else:
                    con.execute(f"ATTACH '{self.target}' AS {dbq}")
                con.execute("BEGIN TRANSACTION")
                for t, cols in tables.items():
                    con.execute(f"CREATE OR REPLACE TABLE {dbq}.main.{_q(t)} AS "
                                f"SELECT {self._select(cols)} FROM memory.main.{_q(t)}")
                rows = sum(len(v) for v in data.values())
                con.execute(f"CREATE TABLE IF NOT EXISTS {dbq}.main._sync_log (synced_at TIMESTAMPTZ, "
                            "tables INTEGER, total_rows BIGINT, nova_version VARCHAR)")
                con.execute(f"INSERT INTO {dbq}.main._sync_log VALUES (now(), ?, ?, ?)",
                            [len(tables), rows, settings.VERSION])
                con.execute("COMMIT")
            except MotherDuckError:
                raise
            except Exception as e:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise MotherDuckError(_clean_error(e, self.token)) from None
            finally:
                con.close()
            res = {"tables": len(tables), "rows": rows, "seconds": round(time.time() - t0, 1)}
            self._remember(True, res)
            return res
        except MotherDuckError as e:
            self._remember(False, {"error": str(e)})
            raise
        finally:
            self._lock.release()

    def _remember(self, ok: bool, info: dict):
        try:
            with self.base.tx() as c:
                self.base.set_meta(c, "md.last", {"ts": time.time(), "ok": ok, **info})
        except Exception:
            pass

    def status_line(self) -> str:
        if not self.configured():
            return "• MotherDuck: sin configurar (MOTHERDUCK_TOKEN)"
        last = self.last()
        if not last:
            return f"• MotherDuck ({self.database}): aún no se ha copiado · /sincronizar"
        when = time.strftime("%d/%m %H:%M", time.localtime(last["ts"]))
        if last.get("ok"):
            return f"✓ MotherDuck ({self.database}): {last['rows']:,} filas en {last['tables']} tablas · {when}"
        return f"✗ MotherDuck ({self.database}): {last.get('error', 'falló')} · {when}"


def _clean_error(e: Exception, token: str) -> str:
    msg = str(e).splitlines()[0] if str(e) else e.__class__.__name__
    if token:
        msg = msg.replace(token, "***")
    low = msg.lower()
    if "token" in low or "unauthorized" in low or "authentication" in low:
        return "MotherDuck rechazó el token (revisa MOTHERDUCK_TOKEN)"
    if "version" in low and "not supported" in low:
        return "esta versión de duckdb no es compatible con MotherDuck (reconstruye el contenedor)"
    return msg[:200]
