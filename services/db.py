"""
services/db.py
--------------
Base de datos de Nova: un solo archivo SQLite (data/nova.db).

  - Modo WAL: se puede leer mientras otro proceso interno escribe (alertas, noticias, Telegram...).
  - Cada tabla tiene la columna `user` ("main" por ahora) para el bot compartido más adelante.
  - Lo que no tiene columna propia se guarda en `extra` (JSON), así no se pierde ningún dato.
  - Migración desde los JSON de versiones anteriores: respaldo previo, importación en una sola
    transacción, verificación de conteos y, solo entonces, los JSON se mueven a data/legacy_json/.
  - Los cachés (riesgo, calendario, Banxico...) siguen siendo archivos: se regeneran solos.
"""

import json
import shutil
import sqlite3
import threading
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from config import settings

USER = settings.NOVA_USER
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    user TEXT NOT NULL, key TEXT NOT NULL, value TEXT, PRIMARY KEY (user, key));

CREATE TABLE IF NOT EXISTS accounts (
    user TEXT NOT NULL, name TEXT NOT NULL, currency TEXT, as_of TEXT, cash REAL, updated TEXT,
    extra TEXT, PRIMARY KEY (user, name));
CREATE TABLE IF NOT EXISTS positions (
    user TEXT NOT NULL, pos INTEGER, account TEXT, symbol TEXT NOT NULL, name TEXT, qty REAL,
    avg_cost REAL, cost_currency TEXT, extra TEXT);
CREATE INDEX IF NOT EXISTS ix_positions_user ON positions (user, account);
CREATE TABLE IF NOT EXISTS fixed_income (
    user TEXT NOT NULL, pos INTEGER, account TEXT, name TEXT, type TEXT, amount REAL, rate REAL,
    maturity TEXT, currency TEXT, as_of TEXT, extra TEXT);
CREATE INDEX IF NOT EXISTS ix_fixed_user ON fixed_income (user, account);

CREATE TABLE IF NOT EXISTS watchlist (
    user TEXT NOT NULL, pos INTEGER, symbol TEXT NOT NULL, name TEXT, extra TEXT,
    PRIMARY KEY (user, symbol));
CREATE TABLE IF NOT EXISTS price_alerts (
    user TEXT NOT NULL, id INTEGER NOT NULL, symbol TEXT, active INTEGER, data TEXT,
    PRIMARY KEY (user, id));

CREATE TABLE IF NOT EXISTS movements (
    user TEXT NOT NULL, key TEXT NOT NULL, account TEXT, date TEXT, type TEXT, symbol TEXT,
    qty REAL, price REAL, amount REAL, commission REAL, tax REAL, folio TEXT, description TEXT,
    currency TEXT, source TEXT, extra TEXT, PRIMARY KEY (user, key));
CREATE INDEX IF NOT EXISTS ix_movements_date ON movements (user, date);
CREATE INDEX IF NOT EXISTS ix_movements_type ON movements (user, type, date);
CREATE TABLE IF NOT EXISTS statement_periods (
    user TEXT NOT NULL, account TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL, currency TEXT,
    value_start REAL, value_end REAL, cash_in REAL, cash_out REAL, securities_in REAL,
    securities_out REAL, extra TEXT, PRIMARY KEY (user, account, start, "end"));
CREATE TABLE IF NOT EXISTS monthly_returns (
    user TEXT NOT NULL, account TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL, gain REAL,
    pct REAL, currency TEXT, as_of TEXT, extra TEXT, PRIMARY KEY (user, account, start, "end"));
CREATE TABLE IF NOT EXISTS realized_gains (
    user TEXT NOT NULL, account TEXT NOT NULL, year TEXT NOT NULL, value REAL, as_of TEXT,
    currency TEXT, PRIMARY KEY (user, account, year));

CREATE TABLE IF NOT EXISTS portfolio_history (
    user TEXT NOT NULL, date TEXT NOT NULL, account TEXT NOT NULL, currency TEXT, value REAL,
    cost REAL, day REAL, total_mxn REAL, PRIMARY KEY (user, date, account));

CREATE TABLE IF NOT EXISTS ai_usage (
    user TEXT NOT NULL, date TEXT NOT NULL, usd REAL, calls INTEGER, tokens_in INTEGER,
    tokens_out INTEGER, web_searches INTEGER, models TEXT, PRIMARY KEY (user, date));

CREATE TABLE IF NOT EXISTS news (
    key TEXT PRIMARY KEY, title TEXT, link TEXT, source TEXT, published TEXT, summary TEXT,
    score REAL, impact INTEGER, assets TEXT, direction TEXT, why TEXT, watch_hits TEXT, logged_at TEXT);
CREATE INDEX IF NOT EXISTS ix_news_published ON news (published);
CREATE TABLE IF NOT EXISTS news_seen (key TEXT PRIMARY KEY, ts REAL);
CREATE TABLE IF NOT EXISTS news_feedback (
    user TEXT NOT NULL, ts REAL, key TEXT, vote TEXT, title TEXT);
CREATE TABLE IF NOT EXISTS news_digests (
    user TEXT NOT NULL, date TEXT NOT NULL, text TEXT, n_items INTEGER, ai INTEGER,
    PRIMARY KEY (user, date));
"""


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


def loads(x, default=None):
    if x in (None, ""):
        return default
    try:
        return json.loads(x)
    except Exception:
        return default


def split(d: dict, known: tuple) -> tuple[list, str | None]:
    """Separa un dict en columnas conocidas + resto como JSON (para no perder campos)."""
    extra = {k: v for k, v in d.items() if k not in known}
    return [d.get(k) for k in known], (dumps(extra) if extra else None)


def merge(row: sqlite3.Row, known: tuple) -> dict:
    out = {k: row[k] for k in known if row[k] is not None}
    out.update(loads(row["extra"], {}) or {})
    return out


class DB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.write_lock = threading.RLock()       # una escritura a la vez (dentro de Nova)
        with self.write_lock:
            c = self.conn()
            c.executescript(SCHEMA)          # executescript hace su propio COMMIT
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode = WAL")
            c.execute("PRAGMA synchronous = NORMAL")
            c.execute("PRAGMA busy_timeout = 30000")
            self._local.c = c
        return c

    @contextmanager
    def tx(self):
        """Transacción: todo o nada."""
        with self.write_lock:
            c = self.conn()
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def rows(self, sql: str, params=()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def one(self, sql: str, params=()):
        r = self.conn().execute(sql, params).fetchone()
        return r[0] if r is not None else None

    def count(self, table: str, user: str | None = USER) -> int:
        if user is None:
            return self.one(f"SELECT COUNT(*) FROM {table}") or 0
        return self.one(f"SELECT COUNT(*) FROM {table} WHERE user = ?", (user,)) or 0

    # ------------------------------------------------------------ meta (clave/valor)
    def get_meta(self, key: str, default=None, user: str = USER):
        v = self.one("SELECT value FROM meta WHERE user = ? AND key = ?", (user, key))
        return loads(v, default) if v is not None else default

    def set_meta(self, c: sqlite3.Connection, key: str, value, user: str = USER):
        c.execute("INSERT OR REPLACE INTO meta (user, key, value) VALUES (?, ?, ?)", (user, key, dumps(value)))

    # ------------------------------------------------------------ respaldo
    def backup_to(self, dest: Path) -> Path:
        """Copia consistente aunque Nova esté escribiendo (API de respaldo de SQLite)."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        out = sqlite3.connect(dest)
        try:
            self.conn().backup(out)
        finally:
            out.close()
        return dest

    def tables(self) -> list[str]:
        return [r[0] for r in self.rows("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]


_REGISTRY: dict[str, DB] = {}
_REG_LOCK = threading.Lock()


def db_path_for(path: Path | None) -> Path:
    """Los archivos de data/ van todos a data/nova.db; otros (pruebas) a su propio .db."""
    if path is None:
        return settings.DATA_DIR / "nova.db"
    path = Path(path)
    if path.parent.resolve() == settings.DATA_DIR.resolve():
        return settings.DATA_DIR / "nova.db"
    return path.with_suffix(".db")


def for_path(path: Path | None = None) -> DB:
    p = db_path_for(path)
    key = str(p.resolve())
    with _REG_LOCK:
        if key not in _REGISTRY:
            _REGISTRY[key] = DB(p)
        return _REGISTRY[key]


def main_db() -> DB:
    return for_path(None)


# ---------------------------------------------------------------- migración desde JSON
def premigration_backup(folder: Path) -> Path | None:
    """Una sola vez: zip de los archivos de datos viejos antes de migrar."""
    folder = Path(folder)
    dest_dir = folder / "legacy_json"
    if list(dest_dir.glob("respaldo_antes_de_sqlite_*.zip")):
        return None
    files = [f for f in folder.iterdir() if f.is_file() and f.suffix in (".json", ".csv", ".jsonl")]
    if not files:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"respaldo_antes_de_sqlite_{datetime.now():%Y%m%d_%H%M%S}.zip"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, arcname=f.name)
    return dest


def archive_legacy(path: Path):
    """Mueve el JSON ya migrado a data/legacy_json/ (no se borra)."""
    path = Path(path)
    if not path.exists():
        return
    dest_dir = path.parent / "legacy_json"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    if dest.exists():
        dest = dest_dir / f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}"
    shutil.move(str(path), str(dest))


class MigrationError(Exception):
    pass


def migrate(legacy: Path, what: str, do_import, expected: int, actual) -> bool:
    """do_import(): escribe en la base (en una transacción). actual(): cuenta lo que quedó.
    Si los conteos no cuadran, no mueve el JSON y lanza MigrationError."""
    legacy = Path(legacy)
    if not legacy.exists():
        return False
    premigration_backup(legacy.parent)
    do_import()
    got = actual()
    if got != expected:
        raise MigrationError(f"{what}: esperaba {expected} registros y quedaron {got}; dejé el JSON original.")
    archive_legacy(legacy)
    print(f"[DB] {what}: {expected} registro(s) migrados de {legacy.name}")
    return True
