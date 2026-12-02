"""v9.1: SQLite + migración desde los JSON viejos (todo en un data/ temporal)."""
import json, os, sys, tempfile, threading, time, zipfile
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from config import settings

data = Path(tempfile.mkdtemp()) / "data"
data.mkdir()
settings.DATA_DIR = data                     # todo lo de este data/ va a data/nova.db

from services import db
from services.portfolio import Portfolio
from services.watchlist import Watchlist
from services.price_alerts import PriceAlerts
from services.history import History
from services.ledger import Ledger
from services.ai_usage import UsageTracker
from services import market_news as mn
from services import news_digest as nd
from services.rss import NewsItem

# ---------------------------------------------------------------- datos "viejos" (v9.0)
now = datetime.now(timezone.utc)
legacy = {
    "portfolio.json": {"positions": [
        {"symbol": "WALMEX.MX", "name": "Walmart", "qty": 100.0, "avg_cost": 55.5, "cost_currency": "MXN",
         "account": "GBM 1234"},
        {"symbol": "AAPL", "name": "Apple", "qty": 3.0, "avg_cost": 180.0, "cost_currency": "USD",
         "account": "GBM 1234", "nota": "campo raro"}],
        "accounts": {"GBM 1234": {"currency": "MXN", "as_of": "2026-10-31", "cash": 1500.25, "updated": "x",
                                  "contrato": "1234"},
                     "Manual USD": {"currency": "USD"}},
        "fixed_income": [{"name": "CETES 28", "type": "cetes", "amount": 10000.0, "rate": 7.1,
                          "maturity": "2026-12-20", "currency": "MXN", "account": "GBM 1234", "as_of": "2026-11-20"},
                         {"name": "Cajita", "type": "cuenta", "amount": 500.0, "rate": None, "maturity": "",
                          "currency": "MXN", "account": "Renta fija MXN", "as_of": "2026-11-01"}]},
    "watchlist.json": {"items": [{"symbol": "NVDA", "name": "NVIDIA"}, {"symbol": "AMXB.MX", "name": ""},
                                 {"symbol": "NVDA", "name": "dup"}]},
    "price_alerts.json": {"alerts": [
        {"id": 3, "symbol": "NVDA", "name": "NVIDIA", "kind": "price", "op": ">", "value": 200, "active": True},
        {"id": 7, "symbol": "AAPL", "name": "Apple", "kind": "pct", "op": "<", "value": -5, "active": False}],
        "next_id": 8},
    "ledger.json": {
        "movements": {"GBM 1234|2026-10-03|deposit||5000.00|": {
            "date": "2026-10-03", "type": "deposit", "symbol": "", "qty": 0.0, "price": 0.0, "amount": 5000.0,
            "commission": 0.0, "tax": 0.0, "folio": "", "description": "SPEI", "currency": "MXN",
            "account": "GBM 1234", "source": "estado"},
            "GBM 1234|2026-10-10|dividend|F1|12.50|AAPL": {
            "date": "2026-10-10", "type": "dividend", "symbol": "AAPL", "qty": 0.0, "price": 0.0, "amount": 12.5,
            "commission": 0.0, "tax": 1.25, "folio": "F1", "description": "DIV", "currency": "MXN",
            "account": "GBM 1234", "source": "estado", "retencion": "10%"}},
        "periods": {"GBM 1234|2026-10-01|2026-10-31": {"account": "GBM 1234", "currency": "MXN",
                                                      "start": "2026-10-01", "end": "2026-10-31",
                                                      "value_start": 100.0, "value_end": 120.0, "cash_in": 5.0}},
        "monthly": {"GBM 1234": {"2026-09-01|2026-09-30": {"start": "2026-09-01", "end": "2026-09-30",
                                                           "gain": 3.0, "pct": 1.2, "currency": "MXN",
                                                           "as_of": "2026-10-31"},
                                 "2026-10-01|2026-10-31": {"start": "2026-10-01", "end": "2026-10-31",
                                                           "gain": 4.0, "pct": 1.5, "currency": "MXN",
                                                           "as_of": "2026-10-31"}}},
        "realized": {"GBM 1234": {"2026": {"value": 321.0, "as_of": "2026-10-31", "currency": "MXN"}}}},
    "ai_usage.json": {"days": {"2026-11-30": {"usd": 0.12, "calls": 4, "in": 1000, "out": 200, "web": 1,
                                              "models": {"claude-haiku-5-5": 0.12}},
                               "2026-12-01": {"usd": 0.30, "calls": 9, "in": 3000, "out": 800, "web": 0,
                                              "models": {"claude-sonnet-5-5": 0.30}}},
                      "total": 0.42, "balance": {"usd": 10.0, "set_on": "2026-11-29", "spent_before": 0.0,
                                                 "warned": []}, "warn_usd": 2.0},
    "market_news.json": {"seen": {"k1": time.time() - 3600, "k2": time.time() - 7200},
                         "log": [NewsItem(title="Banxico recorta la tasa", link="https://x/1", source="El Economista",
                                          published=now - timedelta(hours=5), impact=4, assets=["MXN"],
                                          watch_hits=["WALMEX.MX"]).to_dict(),
                                 NewsItem(title="Nvidia rompe récord", link="https://x/2", source="Reuters",
                                          published=now - timedelta(days=2), impact=3).to_dict()]},
    "news_digest.json": {"date": "2026-12-01", "text": "🌙 Resumen viejo", "n_items": 5, "ai": True},
}
for name, obj in legacy.items():
    (data / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
(data / "history.csv").write_text(
    "date,account,currency,value,cost,day,total_mxn\n"
    "2026-11-28,GBM 1234,MXN,12000.50,10000.00,15.20,12000.50\n"
    "2026-11-29,GBM 1234,MXN,12100.00,10000.00,99.50,12100.00\n", encoding="utf-8")
(data / "feedback.jsonl").write_text('{"ts": 1, "key": "k1", "vote": "+", "title": "t"}\n', encoding="utf-8")
(data / "risk_cache.json").write_text("{}")           # caché: se queda como archivo

# ---------------------------------------------------------------- migración
pf = Portfolio(path=data / "portfolio.json")
assert (data / "nova.db").exists() and not (data / "portfolio.json").exists()
assert (data / "legacy_json" / "portfolio.json").exists()
backups = list((data / "legacy_json").glob("respaldo_antes_de_sqlite_*.zip"))
assert len(backups) == 1 and "ledger.json" in zipfile.ZipFile(backups[0]).namelist()
assert pf.positions() == legacy["portfolio.json"]["positions"], pf.positions()
assert pf.accounts()["GBM 1234"] == legacy["portfolio.json"]["accounts"]["GBM 1234"]
assert pf.accounts()["Manual USD"]["currency"] == "USD" and pf.accounts()["Manual USD"].get("cash") is None
fx = pf.fixed_income()
assert fx[0] == legacy["portfolio.json"]["fixed_income"][0] and fx[1]["rate"] is None and fx[1]["maturity"] == ""

wl = Watchlist(path=data / "watchlist.json", seed=["ZZZ"])
assert wl.symbols() == ["NVDA", "AMXB.MX"], wl.symbols()
al = PriceAlerts(market=None, fx=None, path=data / "price_alerts.json")
assert [a["id"] for a in al._alerts] == [3, 7] and al._next_id == 8 and len(al.active()) == 1
hist = History(path=data / "history.csv")
rows = hist.rows()
assert [r["value"] for r in rows] == ["12000.50", "12100.00"] and rows[0]["day"] == "15.20", rows
assert hist.total_series(date(2026, 11, 29)) == [(date(2026, 11, 29), 12100.0)]
led = Ledger(path=data / "ledger.json")
assert len(led.movements()) == 2 and led.movements(types=("dividend",))[0]["retencion"] == "10%"
assert led.periods()[0]["cash_in"] == 5.0 and led.periods()[0]["value_end"] == 120.0
assert [m["pct"] for m in led.monthly()] == [1.2, 1.5] and led.realized(2026)["GBM 1234"]["value"] == 321.0
assert led.snapshot() == legacy["ledger.json"], "la bitácora cambió al migrar"
us = UsageTracker(path=data / "ai_usage.json")
assert abs(us._d["total"] - 0.42) < 1e-9 and us._d["balance"]["usd"] == 10.0 and len(us._d["days"]) == 2
assert us._d["days"] == legacy["ai_usage.json"]["days"]
mn._LOG_PATH = data / "market_news.json"
svc = mn.MarketNewsService(wl)
assert set(svc._seen) == {"k1", "k2"} and len(svc._log) == 2 and not svc._first_run
assert svc._log[0].watch_hits == ["WALMEX.MX"] or svc._log[1].watch_hits == ["WALMEX.MX"]
nd._PATH = data / "news_digest.json"
dg = nd.NewsDigest(None, wl, pf, None)
assert dg.last()["text"] == "🌙 Resumen viejo"            # todavía del JSON
dg.save({"date": "2026-12-02", "text": "🌙 Hoy", "n_items": 3, "ai": False})
assert dg.last()["text"] == "🌙 Hoy" and not (data / "news_digest.json").exists()

import server
server.FEEDBACK_PATH = data / "feedback.jsonl"
server.save_feedback({"ts": 2, "key": "k2", "vote": "-", "title": "u"})
base = db.main_db()
assert base.count("news_feedback") == 2 and not (data / "feedback.jsonl").exists()

left = sorted(p.name for p in data.iterdir() if p.is_file())
assert left == ["nova.db", "nova.db-shm", "nova.db-wal", "risk_cache.json"] or left == ["nova.db", "risk_cache.json"], left
print("migración ok:", ", ".join(f"{t}={base.count(t, None)}" for t in base.tables()))

# ---------------------------------------------------------------- reabrir: no se duplica nada
db._REGISTRY.clear()
pf2 = Portfolio(path=data / "portfolio.json")
assert pf2.positions() == pf.positions() and Ledger(path=data / "ledger.json").snapshot() == legacy["ledger.json"]
assert Watchlist(path=data / "watchlist.json", seed=["ZZZ"]).symbols() == ["NVDA", "AMXB.MX"]
assert len(list((data / "legacy_json").glob("respaldo_*.zip"))) == 1

# lista vacía a propósito: no se vuelve a sembrar con WATCHLIST
wl2 = Watchlist(path=data / "watchlist.json", seed=["ZZZ"])
wl2._items = []
wl2._save()
assert Watchlist(path=data / "watchlist.json", seed=["ZZZ"]).symbols() == []

# ---------------------------------------------------------------- escrituras normales
pf2.upsert("MSFT", 2, 400, "USD")
pf2.replace_account("GBM 1234", "MXN", [{"symbol": "FUNO11.MX", "qty": 50, "avg_cost": 25}], as_of="2026-11-30",
                    cash=10.0)
pf3 = Portfolio(path=data / "portfolio.json")
assert sorted(p["symbol"] for p in pf3.positions()) == ["FUNO11.MX", "MSFT"]
assert pf3.accounts()["GBM 1234"]["cash"] == 10.0 and "contrato" not in pf3.accounts()["GBM 1234"]
assert pf3.remove_account("GBM 1234") and [f["name"] for f in Portfolio(path=data / "portfolio.json").fixed_income()] == ["Cajita"]

us.record("claude-haiku-5-5", {"input_tokens": 1000, "output_tokens": 100})
us2 = UsageTracker(path=data / "ai_usage.json")
assert us2._d["days"][date.today().isoformat()]["calls"] >= 1 and us2._d["total"] > 0.42

svc._log.append(NewsItem(title="Noticia vieja de hace 30 días", published=now - timedelta(days=30), impact=3))
svc._log.append(NewsItem(title="Noticia de hace 200 días", published=now - timedelta(days=200), impact=3))
svc._save()
titles = [r["title"] for r in base.rows("SELECT title FROM news")]
assert "Noticia vieja de hace 30 días" not in titles   # ya fuera del log en memoria (8 días) antes de guardarse
assert "Banxico recorta la tasa" in titles and "Noticia de hace 200 días" not in titles

# hilos escribiendo a la vez (Telegram + alertas + noticias)
errors = []
def worker(i):
    try:
        for j in range(20):
            hist.snapshot({"accounts": {f"C{i}": {"currency": "MXN", "value": j, "cost": 1, "day": 0}},
                           "total": {"mxn": j}}, day=date(2026, 1, 1) + timedelta(days=j))
            us.record("claude-haiku-5-5", {"input_tokens": 10, "output_tokens": 1})
    except Exception as e:
        errors.append(e)
ths = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
[t.start() for t in ths]
[t.join() for t in ths]
assert not errors, errors
print("escrituras concurrentes ok")

# respaldo consistente
dest = base.backup_to(data.parent / "copia.db")
import sqlite3
c = sqlite3.connect(dest)
assert c.execute("SELECT COUNT(*) FROM movements").fetchone()[0] == 2
c.close()

# ---------------------------------------------------------------- migración que no cuadra: no se mueve el JSON
d2 = Path(tempfile.mkdtemp())
(d2 / "ledger.json").write_text(json.dumps(legacy["ledger.json"]))
real_save = Ledger._bulk_write
Ledger._bulk_write = lambda self, d: None                        # simula que no se escribió nada
try:
    Ledger(path=d2 / "ledger.json")
    raise AssertionError("debió fallar")
except db.MigrationError as e:
    assert "dejé el JSON original" in str(e)
finally:
    Ledger._bulk_write = real_save
assert (d2 / "ledger.json").exists()
print("SQLITE OK")

# ---------------------------------------------------------------- copia a "MotherDuck" (archivo .duckdb local)
import duckdb
from services.motherduck import MotherDuckSync, MotherDuckError
target = str(data.parent / "nova_md.duckdb")
sync = MotherDuckSync(base=base, token="", database="nova", target=target)
r = sync.run()
assert r["tables"] == len(base.tables()) - 1 and r["rows"] > 0, r
con = duckdb.connect(target, read_only=True)
assert con.execute("SELECT COUNT(*) FROM main.movements").fetchone()[0] == 2
t = dict(con.execute("SELECT column_name, data_type FROM duckdb_columns() WHERE table_name = 'movements'").fetchall())
assert t["date"] == "DATE" and t["amount"] == "DOUBLE", t
tn = dict(con.execute("SELECT column_name, data_type FROM duckdb_columns() WHERE table_name = 'news'").fetchall())
assert tn["published"].startswith("TIMESTAMP"), tn
assert "news_seen" not in [x[0] for x in con.execute("SHOW TABLES").fetchall()]
assert con.execute("SELECT COUNT(*) FROM main._sync_log").fetchone()[0] == 1
# fechas vacías → NULL, no error
assert con.execute("SELECT COUNT(*) FROM main.fixed_income WHERE maturity IS NULL").fetchone()[0] == 1
con.close()
sync.run()                                        # segunda vez: reemplaza, no duplica
con = duckdb.connect(target, read_only=True)
assert con.execute("SELECT COUNT(*) FROM main.movements").fetchone()[0] == 2
assert con.execute("SELECT COUNT(*) FROM main._sync_log").fetchone()[0] == 2
con.close()
assert sync.last()["ok"] and "filas" in sync.status_line()
bad = MotherDuckSync(base=base, token="", database="nova")
assert not bad.configured() and "sin configurar" in bad.status_line()
try:
    bad.run(); raise AssertionError
except MotherDuckError as e:
    assert "MOTHERDUCK_TOKEN" in str(e)
print("MOTHERDUCK (local) OK")

# respaldo con la base
from services.health import make_backup
settings.REPORTS_DIR = data.parent / "reports"; settings.REPORTS_DIR.mkdir()
zp = make_backup()
assert "nova.db" in zipfile.ZipFile(zp).namelist() and not list(settings.REPORTS_DIR.glob(".nova_*"))
print("RESPALDO OK")
