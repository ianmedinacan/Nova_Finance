"""v9.2: bitácora incremental + totales con SQL + herramienta query_movements."""
import os, sys, tempfile, time
from datetime import date
from pathlib import Path

os.environ.update({"ANTHROPIC_API_KEY": "", "TELEGRAM_BOT_TOKEN": "", "QUIET_HOURS": "off"})
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from services.ledger import Ledger
from services import ledger_query as lq

tmp = Path(tempfile.mkdtemp())
led = Ledger(path=tmp / "ledger.json")


def mv(d, t, amt, sym="", folio="", tax=0.0, com=0.0, cur=None):
    m = {"date": d, "type": t, "symbol": sym, "qty": 0.0, "price": 0.0, "amount": amt, "commission": com,
         "tax": tax, "folio": folio, "description": "x"}
    if cur:
        m["currency"] = cur
    return m


acct = {"label": "GBM 1111", "currency": "MXN",
        "period": {"start": "2026-10-01", "end": "2026-10-31"}, "summary": {"value_start": 100.0, "value_end": 110.0},
        "monthly_returns": [{"start": "2026-10-01", "end": "2026-10-31", "gain": 5.0, "pct": 1.0}],
        "realized_gain_ytd": 50.0,
        "movements": [mv("2026-10-03", "deposit", 5000, folio="A1"),
                      mv("2026-10-10", "distribution", 120.5, "FUNO11.MX", "D1", tax=36.15),
                      mv("2026-10-10", "capital_return", 20.0, "FUNO11.MX", "D1"),
                      mv("2026-10-12", "dividend", 15.0, "WALMEX.MX", "D2", tax=1.5),
                      mv("2026-10-15", "buy", 1000.0, "FUNO11.MX", "C1", com=2.5),
                      mv("2026-10-20", "sell", 500.0, "WALMEX.MX", "V1", com=1.0),
                      mv("2026-10-21", "fee", 3.0, folio="F1"),
                      mv("2026-10-25", "tax", 0.8, "FUNO11.MX", "T1")]}
r1 = led.add_statement(acct)
assert r1 == {"movements": 8, "period": True}, r1
r2 = led.add_statement(acct)                         # mismo estado: no duplica nada
assert r2 == {"movements": 0, "period": False} and len(led.movements()) == 8
nov = {**acct, "period": {"start": "2026-11-01", "end": "2026-11-30"},
       "summary": {"value_start": 110.0, "value_end": 130.0},
       "monthly_returns": [{"start": "2026-10-01", "end": "2026-10-31", "gain": 6.0, "pct": 1.2},
                           {"start": "2026-11-01", "end": "2026-11-30", "gain": 9.0, "pct": 2.0}],
       "realized_gain_ytd": 80.0,
       "movements": [mv("2026-11-10", "distribution", 130.0, "FUNO11.MX", "D3", tax=39.0),
                     mv("2025-12-15", "dividend", 7.0, "AAPL", "D0", cur="USD")]}
assert led.add_statement(nov) == {"movements": 2, "period": True}
assert [m["pct"] for m in led.monthly()] == [1.2, 2.0], "el estado más reciente debe mandar"
old_oct = {**acct, "monthly_returns": [{"start": "2026-10-01", "end": "2026-10-31", "gain": 1.0, "pct": 0.1}],
           "realized_gain_ytd": 1.0, "movements": []}
led.add_statement(old_oct)                           # estado viejo: no pisa cifras más nuevas
assert led.monthly()[0]["pct"] == 1.2 and led.realized(2026)["GBM 1111"]["value"] == 80.0
assert len(led.periods()) == 2 and led.accounts() == ["GBM 1111"]
print("escritura incremental ok")

# ---- consultas: SQL == suma en Python
allm = led.movements()
assert [m["date"] for m in allm] == sorted(m["date"] for m in allm)
assert [m["folio"] for m in led.movements(limit=2)] == ["T1", "D3"], led.movements(limit=2)
assert len(led.movements(symbol="FUNO")) == 5 and len(led.movements(symbol="funo11.mx")) == 5
assert led.count(types=("sell",), since="2026-01-01") == 1
tot = {(r["type"], r["currency"]): r for r in led.totals(by=("type",))}
for (t, cur), r in tot.items():
    py = sum(m["amount"] for m in allm if m["type"] == t and m["currency"] == cur)
    assert abs(r["amount"] - round(py, 2)) < 1e-9, (t, r, py)
by_month = led.totals(("distribution",), symbol="FUNO11", by=("month",))
assert [(r["month"], r["amount"], r["tax"]) for r in by_month] == [("2026-10", 120.5, 36.15), ("2026-11", 130.0, 39.0)]
assert led.totals(("dividend",), by=("year", "currency"))[0]["currency"] == "USD"
print("totales SQL ok")

# ---- comando /totales
q = lq.parse("dividendos distribuciones FUNO 2026 por=mes", led.accounts(), date(2026, 12, 2))
assert q["types"] == ["dividend", "distribution"] and q["symbol"] == "FUNO" and q["since"] == "2026-01-01"
assert q["by"] == ["month"]
txt = lq.totals_text(led, q)
assert "2026-10" in txt and "$120.50" in txt and "Total MXN: $250.50 en 2" in txt and "ISR retenido $75.15" in txt, txt
txt = lq.totals_text(led, lq.parse("ingresos por=emisora", led.accounts()))
assert "FUNO11" in txt and "WALMEX" in txt and "AAPL" in txt and "Total USD: $7.00" in txt, txt
assert "no se suman pesos con dólares" in txt
txt = lq.totals_text(led, lq.parse("comisiones 2026", led.accounts()))
assert "Comisiones" in txt and "Total MXN: $6.50" in txt, txt           # 2.5 + 1.0 + 3.0
txt = lq.totals_text(led, lq.parse("comisiones 2026 por=tipo", led.accounts()))
assert "compra" in txt and "comisión" in txt, txt
txt = lq.totals_text(led, lq.parse("aportaciones retiros cuenta=1111 por=año", led.accounts()))
assert "GBM 1111" in txt and "$5,000.00" in txt, txt
assert lq.parse("2026-02")["until"] == "2026-02-28" and lq.parse("12m", today=date(2026, 12, 2))["since"] == "2025-12-02"
for bad in ("dividendos por=semana", "desde=ayer", "cuenta=9999"):
    try:
        lq.parse(bad, led.accounts()); raise AssertionError(bad)
    except lq.QueryError:
        pass
assert "No hay movimientos" in lq.totals_text(led, lq.parse("dividendos ZZZZ"))
print("comando /totales ok")

# ---- herramienta de Claude → mismo comando
cmd = lq.tool_command(types=["distribution"], symbol="FUNO11", account="GBM 1111", since="2026-01-01",
                      group_by=["month"])
assert cmd == "/totales tipo=distribution emisora=FUNO11 'cuenta=GBM 1111' desde=2026-01-01 por=month", cmd
q2 = lq.parse(cmd.split(" ", 1)[1], led.accounts())
assert q2["account"] == "GBM 1111" and q2["types"] == ["distribution"] and q2["by"] == ["month"]
assert "Total MXN: $250.50" in lq.totals_text(led, q2)
assert lq.tool_command() == "/totales"

# ---- manuales y borrado
led.add_manual("GBM 1111", "deposit", 1000, date(2026, 11, 20))
led.add_manual("GBM 1111", "withdrawal", 200, date(2026, 11, 25))
assert led.remove_manual(1)["type"] == "withdrawal" and led.remove_manual(1)["type"] == "deposit"
assert led.remove_manual(1) is None
led.remove_account("GBM 1111")
assert not led.has_data() and led.accounts() == []
print("manuales ok")

# ---- velocidad: 5,000 movimientos (≈ 20 años de estados de cuenta)
big = Ledger(path=tmp / "big.json")
movs = [mv(f"{2010 + i // 300}-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}", ["dividend", "buy", "deposit", "distribution"][i % 4],
           float(i % 500) + 0.5, ["FUNO11.MX", "WALMEX.MX", "AAPL", "VOO"][i % 4], f"F{i}") for i in range(5000)]
t0 = time.time()
big.add_statement({"label": "Grande", "currency": "MXN", "movements": movs})
t_load = time.time() - t0
t0 = time.time()
big.add_statement({"label": "Grande", "currency": "MXN", "movements": movs[:50] + [mv("2026-12-01", "dividend", 9.0, "VOO", "NEW")]})
t_inc = time.time() - t0
t0 = time.time()
r = big.totals(("dividend", "distribution"), symbol="FUNO11", since="2020-01-01", by=("year",))
t_q = time.time() - t0
assert r and big.count() == 5001
print(f"5,000 movimientos: carga {t_load*1000:.0f} ms · estado nuevo {t_inc*1000:.1f} ms · consulta {t_q*1000:.1f} ms")
assert t_inc < 0.5 and t_q < 0.2
print("TOTALES OK")
