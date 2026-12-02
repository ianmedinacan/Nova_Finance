"""
services/performance.py
-----------------------
Rendimiento REAL de tus inversiones, con lo que registra la bitácora (services/ledger.py):

  - TIR / XIRR (rendimiento ponderado por dinero): toma en cuenta CUÁNDO metiste o sacaste dinero.
    Punto de partida: el valor de cada cuenta al inicio del primer estado de cuenta que me mandaste.
  - Rendimiento del año por meses (ponderado por tiempo): la tabla mensual del estado de cuenta
    (neto de comisiones) + lo que va desde el último corte hasta hoy.
  - Comparación justa: "si el MISMO dinero, en las MISMAS fechas, hubiera ido a" S&P 500 (en pesos),
    IPC o CETES 28 (tasa de Banxico).
  - Ingresos: dividendos, distribuciones de FIBRAs, reembolsos de capital e intereses; ISR retenido.
  - Ventas del año: ganancia/pérdida fiscal realizada (constancia del estado) e ISR estimado del 10%
    (art. 129 LISR, pago definitivo sobre la ganancia neta del año). Es un estimado, no asesoría fiscal.
"""

import bisect
from datetime import date, timedelta

from services.ledger import FLOW_TYPES, INCOME_TYPES, Ledger
from services.market_data import MarketDataError
from services.portfolio import valuate

MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
ISR_CAPITAL_GAINS = 0.10


def xirr(flows: list[tuple[date, float]]) -> float | None:
    """TIR anual de flujos irregulares. Convención: dinero que METES < 0, lo que sacas o vale hoy > 0."""
    flows = [(d, v) for d, v in flows if abs(v) > 1e-9]
    if len(flows) < 2 or all(v >= 0 for _, v in flows) or all(v <= 0 for _, v in flows):
        return None
    d0 = min(d for d, _ in flows)
    span = [(max((d - d0).days, 0) / 365.0, v) for d, v in flows]

    def npv(r):
        return sum(v / (1.0 + r) ** t for t, v in span)

    lo, hi = -0.9999, 1.0
    f_lo = npv(lo)
    while npv(hi) * f_lo > 0 and hi < 1e6:
        hi *= 4
    if npv(hi) * f_lo > 0:
        return None
    for _ in range(300):                       # bisección: lenta pero nunca diverge
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7 or hi - lo < 1e-10:
            return mid
        if f_mid * f_lo > 0:
            lo, f_lo = mid, f_mid
        else:
            hi = mid
    return (lo + hi) / 2


def period_return(irr: float | None, days: int) -> float | None:
    """TIR anual -> rendimiento del periodo."""
    if irr is None:
        return None
    return (1 + irr) ** (max(days, 0) / 365.0) - 1


class _Series:
    def __init__(self, points: list[tuple[date, float]]):
        self.d = [p[0] for p in points]
        self.v = [p[1] for p in points]

    def at(self, day: date) -> float | None:
        """Último valor en o antes de `day` (si `day` es antes del inicio, None)."""
        i = bisect.bisect_right(self.d, day) - 1
        return self.v[i] if i >= 0 else None

    def last(self) -> float | None:
        return self.v[-1] if self.v else None


class PerformanceEngine:
    def __init__(self, ledger: Ledger, portfolio, market, fx, banxico=None):
        self.ledger, self.portfolio, self.market, self.fx, self.banxico = ledger, portfolio, market, fx, banxico
        self._cache: dict[str, _Series | None] = {}

    # ------------------------------------------------------------ series de precios
    def _hist(self, symbol: str) -> _Series | None:
        if symbol not in self._cache:
            try:
                h = self.market.history(symbol, "10y", ttl=6 * 3600)
                pts = [(b.d, b.c) for b in h.bars if b.c]
                if h.price:
                    pts.append((date.today(), h.price))
                self._cache[symbol] = _Series(sorted(dict(pts).items()))
            except (MarketDataError, Exception):
                self._cache[symbol] = None
        return self._cache[symbol]

    def _usd(self, day: date) -> float | None:
        s = self._hist("MXN=X")
        v = s.at(day) if s else None
        return v or self.fx.to_mxn("USD")

    def _row_mxn(self, r: dict, field: str) -> float:
        return self._to_mxn(r.get(field) or 0.0, r.get("currency") or "MXN", date.fromisoformat(r["date"]))

    def _to_mxn(self, amount: float, currency: str, day: date) -> float:
        if (currency or "MXN") == "MXN":
            return amount
        if currency == "USD":
            return amount * (self._usd(day) or 0)
        return amount * (self.fx.to_mxn(currency) or 0)

    def _cetes(self, start: date, end: date) -> _Series | None:
        """Índice de CETES 28 (capitalización diaria con la tasa vigente de Banxico)."""
        if not self.banxico or not getattr(self.banxico, "available", False):
            return None
        try:
            rates = self.banxico._series(["SF43936"], start - timedelta(days=40), end)
        except Exception:
            return None
        if not rates:
            return None
        rs = _Series(sorted(rates))
        pts, idx, day = [], 1.0, start - timedelta(days=1)
        while day <= end:
            r = rs.at(day) or rs.v[0]
            idx *= 1 + r / 100 / 360
            pts.append((day, idx))
            day += timedelta(days=1)
        return _Series(pts)

    def _benchmarks(self, start: date, today: date) -> dict[str, _Series]:
        out = {}
        spx, usd = self._hist("^GSPC"), self._hist("MXN=X")
        if spx and usd:
            days = sorted(set(spx.d))
            pts = [(d, spx.at(d) * usd.at(d)) for d in days if usd.at(d)]
            if pts:
                out["S&P 500"] = _Series(pts)
        ipc = self._hist("^MXX")
        if ipc:
            out["IPC"] = ipc
        cetes = self._cetes(start, today)
        if cetes:
            out["CETES"] = cetes
        return out

    # ------------------------------------------------------------ cálculo
    def compute(self, today: date | None = None) -> dict:
        today = today or date.today()
        led = self.ledger
        if not led.has_data():
            return {"empty": True}
        val = valuate(self.portfolio, self.market, self.fx)
        now_by_acct = {}
        for name, a in val["accounts"].items():
            k = self.fx.to_mxn(a["currency"]) or 0
            now_by_acct[name] = (a["value"] + (a.get("cash") or 0) + a.get("fixed_value", 0)) * k

        accounts, flows, notes = [], [], []
        initial = deposits = withdrawals = 0.0
        for name in led.accounts():
            pers = led.periods(name)
            movs_all = led.movements(name)
            cur = (pers[0]["currency"] if pers else (movs_all[0]["currency"] if movs_all else "MXN"))
            first = next((p for p in pers if p.get("value_start") is not None), None)
            if first:
                start = date.fromisoformat(first["start"])
                init = self._to_mxn(first["value_start"], cur, start)
            else:
                dep = led.movements(name, FLOW_TYPES)
                if not dep:
                    continue
                start, init = date.fromisoformat(dep[0]["date"]), 0.0
            acc_flows = []
            if init > 0:
                acc_flows.append((start, -init))
            dep_a = wd_a = 0.0
            for m in led.movements(name, FLOW_TYPES, since=start.isoformat()):
                d = date.fromisoformat(m["date"])
                amt = self._to_mxn(m["amount"], m.get("currency") or cur, d)
                if m["type"] == "deposit":
                    acc_flows.append((d, -amt))
                    dep_a += amt
                else:
                    acc_flows.append((d, amt))
                    wd_a += amt
            if name in now_by_acct:
                v_now = now_by_acct[name]
            else:
                last = pers[-1] if pers else None
                v_now = self._to_mxn(last.get("value_end") or 0, cur, today) if last else 0.0
                if v_now > 1:
                    notes.append(f"{name}: ya no está en tu portafolio; uso su último valor del estado de cuenta.")
            accounts.append({"name": name, "start": start, "initial": init, "deposits": dep_a,
                             "withdrawals": wd_a, "value_now": v_now, "statements": len(pers)})
            flows += acc_flows
            initial += init
            deposits += dep_a
            withdrawals += wd_a
        if not accounts:
            return {"empty": True}

        missing = [n for n in now_by_acct if n not in {a["name"] for a in accounts} and now_by_acct[n] > 1]
        if missing:
            notes.append("Sin estados de cuenta cargados (no entran en el cálculo): " + ", ".join(missing))
        start_all = min(a["start"] for a in accounts)
        value_now = sum(a["value_now"] for a in accounts)
        days = (today - start_all).days
        invested = initial + deposits
        profit = value_now + withdrawals - invested
        irr = xirr(flows + [(today, value_now)])
        res = {"empty": False, "today": today, "start": start_all, "days": days, "accounts": accounts,
               "initial": initial, "deposits": deposits, "withdrawals": withdrawals, "invested": invested,
               "net_invested": invested - withdrawals, "value_now": value_now, "profit": profit,
               "irr": irr, "period_return": period_return(irr, days), "notes": notes}

        # ---- comparación: mismo dinero, mismas fechas
        bench = {}
        for bname, s in self._benchmarks(start_all, today).items():
            units, ok = 0.0, True
            for d, v in flows:
                px = s.at(d)
                if not px:
                    ok = False
                    break
                units += (-v) / px
            px_now = s.at(today) or s.last()
            if not ok or not px_now:
                continue
            term = units * px_now
            b_irr = xirr(flows + [(today, term)])
            bench[bname] = {"value": term, "profit": term + withdrawals - invested, "irr": b_irr,
                            "period_return": period_return(b_irr, days)}
        res["bench"] = bench

        # ---- rendimiento del año por meses (tabla del estado + desde el último corte)
        year = today.year
        by_month: dict[tuple[str, str], list[dict]] = {}
        for r in led.monthly():
            by_month.setdefault((r["start"], r["end"]), []).append(r)
        months = []
        for (s_, e_), rows in sorted(by_month.items()):
            if not s_.startswith(str(year)):
                continue
            g = b = 0.0
            for r in rows:
                k = 1.0 if r.get("currency", "MXN") == "MXN" else (self._usd(date.fromisoformat(e_)) or 0)
                gain = (r.get("gain") or 0.0) * k
                if r["pct"]:
                    g += gain
                    b += gain / (r["pct"] / 100)
            pct = g / b * 100 if b else 0.0
            d_s = date.fromisoformat(s_)
            months.append({"label": MESES[d_s.month - 1], "start": s_, "end": e_, "pct": pct, "gain": g})
        last_end = max([m["end"] for m in months] + [p["end"] for p in led.periods()] or [""])
        if last_end and last_end < (today - timedelta(days=1)).isoformat():
            # Solo las cuentas cuyo último corte es last_end (si no, mezclaríamos fechas distintas).
            le = date.fromisoformat(last_end)
            v_end = v_now_sub = f = 0.0
            for a in accounts:
                pers = led.periods(a["name"])
                lastp = pers[-1] if pers else None
                if not lastp or lastp["end"] != last_end or lastp.get("value_end") is None:
                    continue
                v_end += self._to_mxn(lastp["value_end"], lastp["currency"], le)
                v_now_sub += a["value_now"]
                for m in led.movements(a["name"], FLOW_TYPES, since=(le + timedelta(days=1)).isoformat()):
                    amt = self._to_mxn(m["amount"], m.get("currency") or "MXN", date.fromisoformat(m["date"]))
                    f += amt if m["type"] == "deposit" else -amt
            den = v_end + 0.5 * f
            if v_end > 0 and den > 0 and le.year == year:
                pct = (v_now_sub - v_end - f) / den * 100
                d1 = le + timedelta(days=1)
                months.append({"label": f"{d1.day} {MESES[d1.month - 1]}→hoy",
                               "start": d1.isoformat(), "end": today.isoformat(),
                               "pct": pct, "gain": v_now_sub - v_end - f, "partial": True})
        twr = None
        if months:
            acc = 1.0
            for m in months:
                acc *= 1 + m["pct"] / 100
            twr = (acc - 1) * 100
        res["months"], res["twr_ytd"] = months, twr
        ytd_b = {}
        dec31 = date(year - 1, 12, 31)
        if months:
            for bname, s in self._benchmarks(dec31, today).items():
                p0, p1 = s.at(dec31), s.at(today) or s.last()
                if p0 and p1:
                    ytd_b[bname] = (p1 / p0 - 1) * 100
        res["bench_ytd"] = ytd_b

        # ---- ingresos (12 meses) e impuestos retenidos
        # La base suma por día/tipo/emisora/moneda; aquí solo se convierte cada día a pesos (tipo de cambio
        # de ese día), así que se procesan pocas filas aunque haya muchos movimientos.
        since = (today - timedelta(days=365)).isoformat()
        by_type = {t: 0.0 for t in INCOME_TYPES}
        by_symbol: dict[str, float] = {}
        tax = 0.0
        for r in led.totals(INCOME_TYPES, since=since, by=("type", "symbol", "date")):
            amt = self._row_mxn(r, "amount")
            by_type[r["type"]] += amt
            if r["type"] != "capital_return":
                sym = r.get("symbol") or "otros"
                by_symbol[sym] = by_symbol.get(sym, 0.0) + amt
            tax += self._row_mxn(r, "tax")
        tax += sum(self._row_mxn(r, "amount") for r in led.totals(("tax",), since=since, by=("date",)))
        income = by_type["dividend"] + by_type["distribution"] + by_type["interest"]
        covered = min(365, (today - start_all).days)
        annual = income * 365 / covered if covered >= 180 else None      # FIBRAs pagan cada trimestre
        res["income"] = {"by_type": by_type, "by_symbol": sorted(by_symbol.items(), key=lambda kv: -kv[1]),
                         "total": income, "cash_total": income + by_type["capital_return"], "tax": tax,
                         "annual_est": annual, "yield": annual / value_now * 100 if annual and value_now else None,
                         "covered_days": covered}

        # ---- ventas del año, ISR estimado y comisiones
        realized = 0.0
        for name, r in led.realized(year).items():
            realized += self._to_mxn(r["value"], r.get("currency", "MXN"), today)
        ystart = f"{year}-01-01"
        sells = led.count(types=("sell",), since=ystart)
        fees = sum(self._row_mxn(r, "commission") for r in led.totals(("buy", "sell"), since=ystart, by=("date",)))
        fees += sum(self._row_mxn(r, "amount") for r in led.totals(("fee",), since=ystart, by=("date",)))
        res["realized"] = {"year": year, "gain": realized, "isr_est": max(0.0, realized) * ISR_CAPITAL_GAINS,
                           "sells": sells, "fees": fees, "has_data": bool(led.realized(year)) or bool(sells)}
        return res


# ---------------------------------------------------------------- texto
def _m(x: float | None) -> str:
    if x is None:
        return "—"
    return f"-${abs(x):,.0f}" if x < 0 else f"${x:,.0f}"


def _sm(x: float | None) -> str:
    if x is None:
        return "—"
    return ("+" if x >= 0 else "-") + f"${abs(x):,.0f}"


def _p(x: float | None, nd: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{nd}f}%"


def _fecha(d: date) -> str:
    return f"{d.day} {MESES[d.month - 1]} {d.year}"


def performance_text(r: dict) -> str:
    if r.get("empty"):
        return ("Aún no tengo movimientos para medir tu rendimiento real. Mándame tus estados de cuenta "
                "(idealmente todos los meses desde que empezaste, o al menos los de este año) y los voy "
                "registrando. También puedes anotar a mano: /aportacion 5000 2026-03-01 · /retiro 500")
    ann = r["days"] >= 90
    t = [f"📊 Rendimiento real desde el {_fecha(r['start'])} ({r['days']} días)"]
    main = r["irr"] if ann else r["period_return"]
    t.append(f"{'🟢' if (r['profit'] or 0) >= 0 else '🔴'} Ganancia {_sm(r['profit'])} · "
             + (f"TIR {_p(main)} anual" if ann else f"{_p(main)} en el periodo"))
    t.append(f"Valor de inicio {_m(r['initial'])} + aportaciones {_m(r['deposits'])} − retiros "
             f"{_m(r['withdrawals'])} → hoy {_m(r['value_now'])}")
    if r["bench"]:
        t += ["", "⚖️ El mismo dinero, en las mismas fechas, en:"]
        mine = r["value_now"]
        for name, b in r["bench"].items():
            diff = mine - b["value"]
            t.append(f"• {name}: valdría {_m(b['value'])} ({_p(b['irr'] if ann else b['period_return'])}"
                     f"{' anual' if ann else ''}) → tú {'+' if diff >= 0 else '-'}${abs(diff):,.0f}")
    if r["months"]:
        t += ["", f"📅 Rendimiento {r['today'].year} por mes (neto, ponderado por tiempo): {r['twr_ytd']:+.1f}%"]
        t.append("```\n" + "\n".join(f"{m['label']:<9}{m['pct']:+6.2f}%{'  (estimado)' if m.get('partial') else ''}"
                                     for m in r["months"]) + "\n```")
        if r["bench_ytd"]:
            t.append("En el año: " + " · ".join(f"{k} {v:+.1f}%" for k, v in r["bench_ytd"].items()))
    inc = r["income"]
    if inc["cash_total"]:
        bt = inc["by_type"]
        t += ["", "💰 Ingresos (últimos 12 meses)"]
        parts = [("Dividendos", bt["dividend"]), ("Distribuciones FIBRA", bt["distribution"]),
                 ("Intereses", bt["interest"]), ("Reembolsos de capital", bt["capital_return"])]
        t.append(" · ".join(f"{k} ${v:,.2f}" for k, v in parts if v))
        if inc["tax"]:
            t.append(f"ISR retenido: ${inc['tax']:,.2f}")
        if inc["by_symbol"]:
            t.append("Por emisora: " + ", ".join(f"{s.replace('.MX', '')} ${v:,.2f}" for s, v in inc["by_symbol"][:6]))
        if inc["annual_est"]:
            t.append(f"Al ritmo actual: ≈ ${inc['annual_est']:,.0f} al año"
                     + (f" ({inc['yield']:.1f}% de tu portafolio)" if inc["yield"] else ""))
    rz = r["realized"]
    if rz["has_data"] or rz["fees"]:
        t += ["", f"🧾 Ventas {rz['year']}"]
        g = rz["gain"]
        t.append(f"Ganancia fiscal realizada: {'+' if g >= 0 else '-'}${abs(g):,.2f} ({rz['sells']} venta(s) registradas)")
        t.append(f"ISR estimado (10% sobre la ganancia neta del año): ${rz['isr_est']:,.2f}"
                 + (" — con pérdida no hay ISR, y la pérdida se puede restar de ganancias del mismo año"
                    if rz["gain"] < 0 else ""))
        if rz["fees"]:
            t.append(f"Comisiones pagadas: ${rz['fees']:,.2f}")
    for n in r["notes"]:
        t.append(f"ⓘ {n}")
    t.append("\nTIR = rendimiento que toma en cuenta cuándo metiste y sacaste dinero. Estimados con tus "
             "estados de cuenta; no es asesoría fiscal ni financiera.")
    return "\n".join(t)
