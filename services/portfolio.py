"""
services/portfolio.py
---------------------
Tu portafolio real, por CUENTA y en la MONEDA de cada cuenta.

  - Cuenta en pesos (ej. GBM): todo se mide en MXN. Si tienes AAPL por el
    SIC, su valor se convierte a pesos con el dólar del momento, así tu
    ganancia incluye el efecto del tipo de cambio (como la ves en GBM).
  - Cuenta en dólares (ej. Revolut, Interactive Brokers, Schwab): todo se
    mide en USD, sin conversiones; tu ganancia es en dólares.
  - Además: total combinado en pesos y en dólares.

  - Renta fija (CETES, bonos, pagarés, fondos de deuda, cuentas que pagan
    rendimiento): se guarda el monto del estado de cuenta y se estima su
    valor de hoy con la tasa anual (interés simple, hasta el vencimiento).

Se llena mandándole tus estados de cuenta al bot de Telegram (PDF, captura o
Excel) o a mano con /posicion y /rentafija. Se guarda en data/portfolio.json.
"""

import json
import threading
import time
from datetime import date, datetime
from pathlib import Path

from config import settings
from services import db
from services.market_data import MarketDataError

_PATH: Path = settings.DATA_DIR / "portfolio.json"


def manual_account(currency: str) -> str:
    return f"Manual {currency.upper()}"


class Portfolio:
    def __init__(self, path: Path = _PATH):
        self._path = path
        self._lock = threading.Lock()
        self._db = db.for_path(path)
        self._data = {"positions": [], "accounts": {}, "fixed_income": []}
        if self._db.count("accounts") == 0 and path.exists():
            self._migrate(path)
        self._load()

    # ---- almacenamiento (SQLite)
    _POS = ("account", "symbol", "name", "qty", "avg_cost", "cost_currency")
    _FIX = ("account", "name", "type", "amount", "rate", "maturity", "currency", "as_of")
    _ACC = ("currency", "as_of", "cash", "updated")

    def _load(self):
        u = db.USER
        accounts = {}
        for r in self._db.rows("SELECT * FROM accounts WHERE user = ? ORDER BY rowid", (u,)):
            accounts[r["name"]] = db.merge(r, self._ACC) | {"cash": r["cash"]}
        self._data = {
            "accounts": accounts,
            "positions": [db.merge(r, self._POS) for r in
                          self._db.rows("SELECT * FROM positions WHERE user = ? ORDER BY pos", (u,))],
            "fixed_income": [db.merge(r, self._FIX) | {"rate": r["rate"]} for r in
                             self._db.rows("SELECT * FROM fixed_income WHERE user = ? ORDER BY pos", (u,))],
        }

    def _save(self):
        u = db.USER
        with self._db.tx() as c:
            for t in ("accounts", "positions", "fixed_income"):
                c.execute(f"DELETE FROM {t} WHERE user = ?", (u,))
            for name, a in self._data["accounts"].items():
                vals, extra = db.split(a, self._ACC)
                c.execute("INSERT INTO accounts (user, name, currency, as_of, cash, updated, extra) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)", (u, name, *vals, extra))
            for i, p in enumerate(self._data["positions"]):
                vals, extra = db.split(p, self._POS)
                c.execute("INSERT INTO positions (user, pos, account, symbol, name, qty, avg_cost, cost_currency, "
                          "extra) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (u, i, *vals, extra))
            for i, f in enumerate(self._data["fixed_income"]):
                vals, extra = db.split(f, self._FIX)
                c.execute("INSERT INTO fixed_income (user, pos, account, name, type, amount, rate, maturity, "
                          "currency, as_of, extra) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (u, i, *vals, extra))

    def _migrate(self, legacy: Path):
        try:
            old = json.loads(legacy.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[DB] portfolio.json ilegible, no se migra: {e}")
            return
        self._data = {"positions": list(old.get("positions") or []), "accounts": dict(old.get("accounts") or {}),
                      "fixed_income": list(old.get("fixed_income") or [])}
        n = len(self._data["positions"]) + len(self._data["accounts"]) + len(self._data["fixed_income"])
        db.migrate(legacy, "Portafolio", self._save, n,
                   lambda: sum(self._db.count(t) for t in ("accounts", "positions", "fixed_income")))

    # ---- lectura
    def positions(self) -> list[dict]:
        with self._lock:
            return [dict(p) for p in self._data["positions"]]

    def accounts(self) -> dict:
        with self._lock:
            return {k: dict(v) for k, v in self._data["accounts"].items()}

    def account_currency(self, account: str) -> str:
        return (self._data["accounts"].get(account, {}).get("currency") or "MXN").upper()

    def has_positions(self) -> bool:
        """¿Hay acciones/ETFs? (lo que tiene precio de mercado)"""
        return bool(self._data["positions"])

    def has_any(self) -> bool:
        return bool(self._data["positions"] or self._data["fixed_income"])

    def fixed_income(self) -> list[dict]:
        with self._lock:
            return [dict(f) for f in self._data["fixed_income"]]

    def symbols(self) -> list[str]:
        return list(dict.fromkeys(p["symbol"] for p in self.positions()))

    # ---- escritura
    def replace_account(self, account: str, currency: str, positions: list[dict],
                        as_of: str = "", cash: float | None = None, fixed_income: list[dict] | None = None):
        """Reemplaza TODAS las posiciones (y la renta fija) de una cuenta con las del estado de cuenta."""
        account = account or "Estado de cuenta"
        currency = (currency or "MXN").upper()
        with self._lock:
            self._data["fixed_income"] = [f for f in self._data["fixed_income"] if f.get("account") != account]
            for f in fixed_income or []:
                self._data["fixed_income"].append(_clean_fixed(f, account, currency, as_of))
            keep = [p for p in self._data["positions"] if p.get("account") != account]
            new = [{"symbol": p["symbol"].upper(), "name": p.get("name", ""),
                    "qty": float(p["qty"]), "avg_cost": float(p.get("avg_cost") or 0),
                    "cost_currency": (p.get("cost_currency") or currency).upper(),
                    "account": account} for p in positions]
            self._data["positions"] = keep + new
            self._data["accounts"][account] = {
                "currency": currency, "as_of": as_of, "cash": cash,
                "updated": datetime.now().isoformat(timespec="minutes")}
            self._save()

    def upsert(self, symbol: str, qty: float, avg_cost: float, currency: str = "MXN",
               account: str | None = None, name: str = ""):
        """Posición manual. Por defecto va a la cuenta 'Manual MXN' o 'Manual USD'."""
        symbol, currency = symbol.upper(), currency.upper()
        account = account or manual_account(currency)
        with self._lock:
            acct = self._data["accounts"].setdefault(account, {"currency": currency})
            acct["updated"] = datetime.now().isoformat(timespec="minutes")
            self._data["positions"] = [p for p in self._data["positions"]
                                       if not (p["symbol"] == symbol and p.get("account") == account)]
            if qty > 0:
                self._data["positions"].append({"symbol": symbol, "name": name, "qty": float(qty),
                                                "avg_cost": float(avg_cost), "cost_currency": currency,
                                                "account": account})
            self._save()
        return account

    def add_fixed(self, name: str, amount: float, rate: float | None = None, maturity: str = "",
                  currency: str = "MXN", kind: str = "", account: str | None = None) -> str:
        """Renta fija a mano. Si ya existe con ese nombre en la cuenta, la reemplaza."""
        currency = currency.upper()
        account = account or f"Renta fija {currency}"
        with self._lock:
            self._data["accounts"].setdefault(account, {"currency": currency})
            self._data["accounts"][account]["updated"] = datetime.now().isoformat(timespec="minutes")
            self._data["fixed_income"] = [f for f in self._data["fixed_income"]
                                          if not (f["name"].lower() == name.lower() and f.get("account") == account)]
            self._data["fixed_income"].append(_clean_fixed(
                {"name": name, "amount": amount, "rate": rate, "maturity": maturity, "currency": currency,
                 "type": kind}, account, currency, date.today().isoformat()))
            self._save()
        return account

    def remove_fixed(self, name: str) -> int:
        with self._lock:
            before = len(self._data["fixed_income"])
            self._data["fixed_income"] = [f for f in self._data["fixed_income"]
                                          if name.lower() not in f["name"].lower()]
            n = before - len(self._data["fixed_income"])
            if n:
                self._save()
            return n

    def remove(self, symbol: str, account: str | None = None) -> int:
        symbol = symbol.upper()
        with self._lock:
            before = len(self._data["positions"])
            self._data["positions"] = [
                p for p in self._data["positions"]
                if not ((p["symbol"] == symbol or p["symbol"].split(".")[0] == symbol)
                        and (account is None or p.get("account") == account))]
            removed = before - len(self._data["positions"])
            if removed:
                self._save()
            return removed

    def remove_account(self, account: str) -> bool:
        with self._lock:
            match = next((a for a in self._data["accounts"] if a.lower() == account.lower()), None)
            if not match:
                return False
            self._data["accounts"].pop(match)
            self._data["positions"] = [p for p in self._data["positions"] if p.get("account") != match]
            self._data["fixed_income"] = [f for f in self._data["fixed_income"] if f.get("account") != match]
            self._save()
            return True


FIXED_TYPES = {"cetes": "CETES", "bono": "Bonos", "bonos": "Bonos", "pagare": "Pagarés", "pagaré": "Pagarés",
               "pagarés": "Pagarés", "fondo de deuda": "Fondos de deuda", "fondo": "Fondos de deuda",
               "cuenta remunerada": "Cuentas con rendimiento", "cuenta": "Cuentas con rendimiento",
               "cajita": "Cuentas con rendimiento", "apartado": "Cuentas con rendimiento",
               "mercado pago": "Cuentas con rendimiento", "nu ": "Cuentas con rendimiento",
               "reporto": "Pagarés", "plazo": "Pagarés",
               "udibonos": "Bonos", "bondes": "Bonos", "treasury": "Bonos", "t-bill": "Bonos"}


def fixed_kind(f: dict) -> str:
    raw = (f.get("type") or "").lower()
    for k, v in FIXED_TYPES.items():
        if k in raw or k in (f.get("name") or "").lower():
            return v
    return "Otra renta fija"


def _clean_fixed(f: dict, account: str, currency: str, as_of: str) -> dict:
    def num(x):
        try:
            return float(str(x).replace(",", "").replace("$", "").replace("%", "")) if x not in (None, "") else None
        except ValueError:
            return None
    return {"name": str(f.get("name") or "Renta fija")[:50], "type": str(f.get("type") or "")[:30],
            "amount": num(f.get("amount")) or 0.0, "rate": num(f.get("rate")),
            "maturity": str(f.get("maturity") or "")[:10],
            "currency": (f.get("currency") or currency or "MXN").upper()[:3],
            "account": account, "as_of": (str(f.get("as_of") or as_of or date.today().isoformat()))[:10]}


def fixed_value(f: dict, today: date | None = None) -> float:
    """Valor estimado hoy: monto × (1 + tasa × días/365), interés simple hasta el vencimiento."""
    today = today or date.today()
    amount, rate = f.get("amount") or 0.0, f.get("rate")
    if not rate:
        return amount
    try:
        start = date.fromisoformat(f["as_of"])
    except Exception:
        return amount
    end = today
    try:
        if f.get("maturity"):
            end = min(end, date.fromisoformat(f["maturity"]))
    except Exception:
        pass
    days = max(0, (end - start).days)
    return amount * (1 + rate / 100 * days / 365)


class FX:
    """Tipos de cambio (Yahoo: MXN=X = pesos por dólar)."""

    def __init__(self, market):
        self._market = market
        self._cache: dict[str, tuple[float, float]] = {}

    def to_mxn(self, currency: str) -> float | None:
        cur = (currency or "MXN").upper()
        if cur == "MXN":
            return 1.0
        hit = self._cache.get(cur)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        pair = "MXN=X" if cur == "USD" else f"{cur}MXN=X"
        try:
            rate = float(self._market.quote(pair)["price"])
        except Exception:
            return hit[1] if hit else None
        self._cache[cur] = (time.time(), rate)
        return rate

    def rate(self, src: str, dst: str) -> float | None:
        """Cuántas unidades de dst vale 1 unidad de src."""
        src, dst = (src or "MXN").upper(), (dst or "MXN").upper()
        if src == dst:
            return 1.0
        a, b = self.to_mxn(src), self.to_mxn(dst)
        if a is None or b is None or b == 0:
            return None
        return a / b


def valuate(portfolio: Portfolio, market, fx: FX) -> dict:
    """Valuación por cuenta (en su moneda) + total combinado en MXN y USD."""
    accounts: dict[str, dict] = {}
    errors = []
    for p in portfolio.positions():
        acct = p.get("account") or "Sin cuenta"
        cur = portfolio.account_currency(acct)
        a = accounts.setdefault(acct, {"currency": cur, "rows": []})
        try:
            q = market.quote(p["symbol"])
        except MarketDataError as e:
            errors.append(f"{p['symbol']}: {e}")
            continue
        r_px = fx.rate(q["currency"] or "MXN", cur)
        r_cost = fx.rate(p["cost_currency"], cur)
        if r_px is None or r_cost is None:
            errors.append(f"{p['symbol']}: sin tipo de cambio")
            continue
        qty = p["qty"]
        value = qty * q["price"] * r_px
        cost = qty * p["avg_cost"] * r_cost
        day = qty * (q["price"] - q["prev_close"]) * r_px if q["prev_close"] else 0.0
        a["rows"].append({
            "symbol": p["symbol"], "name": p.get("name") or q["name"], "qty": qty,
            "avg_cost": p["avg_cost"], "cost_currency": p["cost_currency"],
            "price": q["price"], "price_currency": q["currency"],
            "value": value, "cost": cost, "day": day, "day_pct": q["change_pct"],
            "pnl": value - cost if cost else None,
            "pnl_pct": (value / cost - 1) * 100 if cost else None})

    for f in portfolio.fixed_income():
        acct = f.get("account") or "Renta fija"
        cur = portfolio.account_currency(acct)
        a = accounts.setdefault(acct, {"currency": cur, "rows": []})
        r = fx.rate(f["currency"], cur)
        if r is None:
            errors.append(f"{f['name']}: sin tipo de cambio")
            continue
        a.setdefault("fixed", []).append({**f, "value": fixed_value(f) * r, "kind": fixed_kind(f)})

    tot_mxn = {"value": 0.0, "cost": 0.0, "day": 0.0, "fixed": 0.0, "cash": 0.0, "equity": 0.0}
    for name, a in accounts.items():
        a.setdefault("fixed", [])
        a["fixed_value"] = sum(f["value"] for f in a["fixed"])
        rows = a["rows"]
        a["value"] = sum(r["value"] for r in rows)
        a["cost"] = sum(r["cost"] for r in rows if r["cost"])
        a["day"] = sum(r["day"] for r in rows)
        a["pnl"] = a["value"] - a["cost"] if a["cost"] else None
        a["pnl_pct"] = (a["value"] / a["cost"] - 1) * 100 if a["cost"] else None
        a["day_pct"] = a["day"] / (a["value"] - a["day"]) * 100 if a["value"] - a["day"] else None
        cash = portfolio.accounts().get(name, {}).get("cash")
        a["cash"] = cash
        rows.sort(key=lambda r: -r["value"])
        k = fx.to_mxn(a["currency"]) or 0
        tot_mxn["value"] += (a["value"] + (cash or 0) + a["fixed_value"]) * k
        tot_mxn["cost"] += a["cost"] * k
        tot_mxn["day"] += a["day"] * k
        tot_mxn["fixed"] += a["fixed_value"] * k
        tot_mxn["cash"] += (cash or 0) * k
        tot_mxn["equity"] += a["value"] * k

    usd = fx.to_mxn("USD")
    total = {
        "mxn": tot_mxn["value"], "usd": tot_mxn["value"] / usd if usd else None,
        "equity_mxn": tot_mxn["equity"], "fixed_mxn": tot_mxn["fixed"], "cash_mxn": tot_mxn["cash"],
        "day_mxn": tot_mxn["day"], "usd_rate": usd,
        "day_pct": tot_mxn["day"] / (tot_mxn["value"] - tot_mxn["day"]) * 100
        if tot_mxn["value"] - tot_mxn["day"] else None,
    }
    return {"accounts": accounts, "total": total, "errors": errors}


def change_since(portfolio: Portfolio, market, fx: FX, ref: date) -> dict:
    """Cambio de cada cuenta (en su moneda) desde el cierre previo a `ref`.
    Lunes: ref = este lunes -> vs viernes. Viernes: ref = lunes -> la semana."""
    accounts: dict[str, dict] = {}
    for p in portfolio.positions():
        acct = p.get("account") or "Sin cuenta"
        cur = portfolio.account_currency(acct)
        a = accounts.setdefault(acct, {"currency": cur, "then": 0.0, "now": 0.0, "rows": []})
        try:
            h = market.history(p["symbol"], "3mo", ttl=120)
        except MarketDataError:
            continue
        before = [b for b in h.bars if b.d < ref]
        rate = fx.rate(h.currency or "MXN", cur)
        if not before or rate is None:
            continue
        price = h.price if h.price is not None else h.bars[-1].c
        then, now = p["qty"] * before[-1].c * rate, p["qty"] * price * rate
        a["then"] += then
        a["now"] += now
        a["rows"].append({"symbol": p["symbol"], "chg": now - then,
                          "pct": (now / then - 1) * 100 if then else None})
    total_mxn = 0.0
    for a in accounts.values():
        a["chg"] = a["now"] - a["then"]
        a["pct"] = (a["now"] / a["then"] - 1) * 100 if a["then"] else None
        a["rows"].sort(key=lambda r: -abs(r["chg"]))
        total_mxn += a["chg"] * (fx.to_mxn(a["currency"]) or 0)
    return {"accounts": accounts, "total_mxn": total_mxn}


# ---------------------------------------------------------------- formato
def money(x: float | None, cur: str = "MXN") -> str:
    if x is None:
        return "—"
    sym = "US$" if cur == "USD" else "$"
    return f"{sym}{x:,.0f}" if abs(x) >= 1000 else f"{sym}{x:,.2f}"


def signed_money(x: float | None, cur: str = "MXN") -> str:
    if x is None:
        return "—"
    return ("+" if x >= 0 else "-") + money(abs(x), cur)


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x:+.1f}%"


def fixed_text_rows(fixed: list[dict], cur: str) -> list[str]:
    lines = []
    for f in sorted(fixed, key=lambda x: -x["value"]):
        extra = []
        if f.get("rate"):
            extra.append(f"{f['rate']:.2f}% anual")
        if f.get("maturity"):
            try:
                d = date.fromisoformat(f["maturity"])
                extra.append(("vence " if d >= date.today() else "venció ") + d.strftime("%d/%m/%y"))
            except Exception:
                pass
        lines.append(f"• {f['name']}: {money(f['value'], cur)}" + (f" ({', '.join(extra)})" if extra else ""))
    return lines


def consolidate(val: dict, fx: FX) -> dict:
    """Junta todas las cuentas en una sola vista en pesos: la misma emisora en varios
    contratos se suma (títulos, valor, costo) y el costo promedio queda ponderado."""
    pos: dict[str, dict] = {}
    fixed, cash, accounts = [], 0.0, []
    for name, a in val["accounts"].items():
        k = fx.to_mxn(a["currency"]) or 0
        if a["rows"] or a.get("fixed") or a.get("cash"):
            accounts.append(name)
        for r in a["rows"]:
            p = pos.setdefault(r["symbol"], {
                "symbol": r["symbol"], "name": r["name"], "qty": 0.0, "value": 0.0, "cost": 0.0,
                "day": 0.0, "price": r["price"], "price_currency": r["price_currency"],
                "day_pct": r["day_pct"], "accounts": [], "cost_known": True})
            p["qty"] += r["qty"]
            p["value"] += r["value"] * k
            p["day"] += r["day"] * k
            if r["cost"]:
                p["cost"] += r["cost"] * k
            else:
                p["cost_known"] = False
            p["accounts"].append(name)
        for f in a.get("fixed", []):
            fixed.append({**f, "value": f["value"] * k, "account": name})
        cash += (a.get("cash") or 0) * k
    tot = val["total"]
    total = tot["mxn"] or 0.0
    rows = sorted(pos.values(), key=lambda p: -p["value"])
    for p in rows:
        ok = p["cost_known"] and p["cost"] > 0
        p["pnl"] = p["value"] - p["cost"] if ok else None
        p["pnl_pct"] = (p["value"] / p["cost"] - 1) * 100 if ok else None
        p["avg_cost_mxn"] = p["cost"] / p["qty"] if ok and p["qty"] else None
        p["weight"] = p["value"] / total * 100 if total else 0.0
    fixed.sort(key=lambda f: -f["value"])
    for f in fixed:
        f["weight"] = f["value"] / total * 100 if total else 0.0
    with_cost = [p for p in rows if p["pnl"] is not None]
    cost = sum(p["cost"] for p in with_cost)
    pnl = sum(p["pnl"] for p in with_cost)
    return {"rows": rows, "fixed": fixed, "cash": cash, "accounts": accounts, "total": total,
            "usd": tot.get("usd"), "usd_rate": tot.get("usd_rate"),
            "equity": tot["equity_mxn"], "fixed_total": tot["fixed_mxn"], "cash_total": tot["cash_mxn"],
            "day": tot["day_mxn"], "day_pct": tot["day_pct"],
            "cost": cost, "pnl": pnl if with_cost else None,
            "pnl_pct": pnl / cost * 100 if cost else None, "errors": val["errors"]}


def _share(p: float) -> str:
    return f"{p:.1f}%" if (0 < p < 1 or 99.5 <= p < 100) else f"{p:.0f}%"


def _short(sym: str) -> str:
    return sym.replace(".MX", "")


def portfolio_text(val: dict, portfolio: Portfolio, fx: FX | None = None) -> str:
    """Vista consolidada: todas tus inversiones en una sola tabla, en pesos."""
    if not val["accounts"]:
        return accounts_text(val, portfolio)
    if fx is None:
        return accounts_text(val, portfolio)
    c = consolidate(val, fx)
    tot = c["total"]
    t = [f"💼 Portafolio consolidado: {money(tot)} MXN" + (f" ≈ {money(c['usd'], 'USD')}" if c["usd"] else "")]
    if c["day"]:
        t.append(f"{'🟢' if c['day'] >= 0 else '🔴'} Hoy {signed_money(c['day'])} ({pct(c['day_pct'])})"
                 + (f" · Ganancia total {signed_money(c['pnl'])} ({pct(c['pnl_pct'])})" if c["pnl"] is not None
                    else ""))
    elif c["pnl"] is not None:
        t.append(f"Ganancia total {signed_money(c['pnl'])} ({pct(c['pnl_pct'])})")
    if tot:
        parts = [("Acciones", c["equity"]), ("Renta fija", c["fixed_total"]), ("Efectivo", c["cash_total"])]
        t.append(" · ".join(f"{k} {_share(v / tot * 100)}" for k, v in parts if v > 0))
    if c["rows"]:
        lines = [f"{'Emisora':<10}{'Valor':>9}{'Peso':>5}{'G/P':>7}{'Hoy':>6}"]
        for r in c["rows"]:
            lines.append(f"{_short(r['symbol'])[:9]:<10}{'$' + format(r['value'], ',.0f'):>9}"
                         f"{_share(r['weight']):>5}{pct(r['pnl_pct']):>7}{pct(r['day_pct']):>6}")
        t += ["", f"📈 Acciones y ETFs · {money(c['equity'])}", "```\n" + "\n".join(lines) + "\n```"]
        multi = [r for r in c["rows"] if len(set(r["accounts"])) > 1]
        if multi:
            t.append("Sumadas de varias cuentas: " + ", ".join(_short(r["symbol"]) for r in multi))
    if c["fixed"]:
        t += ["", f"🏛 Renta fija · {money(c['fixed_total'])} (valor estimado hoy)"] + fixed_text_rows(c["fixed"], "MXN")
    if c["cash"]:
        t += ["", f"💵 Efectivo · {money(c['cash'])}"]
    foot = []
    if c["usd_rate"]:
        foot.append(f"Dólar ${c['usd_rate']:.2f}")
    if c["accounts"]:
        foot.append(f"{len(c['accounts'])} cuenta(s): " + ", ".join(c["accounts"]))
    t += ["", " · ".join(foot)] if foot else []
    if c["errors"]:
        t.append("Sin datos: " + ", ".join(e.split(":")[0] for e in c["errors"]))
    t.append("Tarjeta: /portafolio · Por cuenta: /portafolio cuentas. No es asesoría financiera.")
    return "\n".join(t)


def accounts_text(val: dict, portfolio: Portfolio) -> str:
    """Vista por estado de cuenta (la de antes)."""
    if not val["accounts"]:
        return ("Aún no tengo tu portafolio. Mándame tus estados de cuenta (PDF, captura o Excel) "
                "por Telegram, o agrega a mano:\n/posicion AAPL 3 4200 MXN  (acciones en pesos)\n"
                "/posicion VOO 2 480 USD   (acciones en dólares)\n"
                "/rentafija CETES 50000 10.5% 2027-03-15   (renta fija)")
    info = portfolio.accounts()
    t = ["💼 Tu portafolio"]
    for name, a in val["accounts"].items():
        cur = a["currency"]
        as_of = info.get(name, {}).get("as_of") or info.get(name, {}).get("updated", "")[:10]
        t += ["", f"🏦 {name} — en {'dólares' if cur == 'USD' else 'pesos'}"
                  + (f" (estado al {as_of})" if as_of else "")]
        if a["rows"]:
            lines = [f"{'Símbolo':<10}{'Cant':>7}{'Valor':>12}{'G/P':>8}{'Hoy':>7}"]
            for r in a["rows"]:
                qty = f"{r['qty']:,.0f}" if r["qty"] == int(r["qty"]) else f"{r['qty']:,.3g}"
                lines.append(f"{r['symbol'][:9]:<10}{qty:>7}{money(r['value'], cur):>12}"
                             f"{pct(r['pnl_pct']):>8}{pct(r['day_pct']):>7}")
            t += ["```\n" + "\n".join(lines) + "\n```",
                  f"Acciones: {money(a['value'], cur)} · Costo: {money(a['cost'], cur)} · "
                  f"Ganancia: {signed_money(a['pnl'], cur)} ({pct(a['pnl_pct'])})",
                  f"Hoy: {signed_money(a['day'], cur)} ({pct(a['day_pct'])})"]
        if a.get("fixed"):
            t += [f"Renta fija: {money(a['fixed_value'], cur)} (valor estimado hoy)"] + fixed_text_rows(a["fixed"], cur)
        if a.get("cash"):
            t.append(f"Efectivo: {money(a['cash'], cur)}")
    tot = val["total"]
    t += ["", f"🧮 Total: {money(tot['mxn'])} MXN" + (f" ≈ {money(tot['usd'], 'USD')}" if tot["usd"] else "")]
    if tot["mxn"]:
        parts = [("Acciones", tot["equity_mxn"]), ("Renta fija", tot["fixed_mxn"]), ("Efectivo", tot["cash_mxn"])]
        t.append(" · ".join(f"{k} {v / tot['mxn'] * 100:.0f}%" for k, v in parts if v > 0))
    if tot["day_mxn"]:
        t.append(f"Hoy: {signed_money(tot['day_mxn'])} MXN ({pct(tot['day_pct'])})")
    if tot.get("usd_rate"):
        t.append(f"Dólar: ${tot['usd_rate']:.2f}")
    if val["errors"]:
        t.append("Sin datos: " + ", ".join(e.split(":")[0] for e in val["errors"]))
    t.append("(Precios de Yahoo con posible retraso; la renta fija es un estimado con su tasa. "
             "No es asesoría financiera.)")
    return "\n".join(t)


def weekly_text(chg: dict, label: str) -> str:
    """Bloque para los resúmenes semanales."""
    if not chg["accounts"]:
        return ""
    t = [f"💼 Tu portafolio {label}:"]
    for name, a in chg["accounts"].items():
        cur = a["currency"]
        best = ", ".join(f"{r['symbol']} {signed_money(r['chg'], cur)}" for r in a["rows"][:3])
        t.append(f"• {name}: {signed_money(a['chg'], cur)} ({pct(a['pct'])}) · valor {money(a['now'], cur)}"
                 + (f"\n   mayores movimientos: {best}" if best else ""))
    if len(chg["accounts"]) > 1:
        t.append(f"• Total en pesos: {signed_money(chg['total_mxn'])}")
    return "\n".join(t)
