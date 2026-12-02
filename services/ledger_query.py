"""
services/ledger_query.py
------------------------
Respuestas exactas y baratas a preguntas de "¿cuánto...?" sobre tu bitácora:

    /totales dividendos FUNO 2026
    /totales ingresos 12m por=mes
    /totales aportaciones retiros desde=2026-01-01 por=cuenta
    /totales comisiones 2026 por=emisora

La base de datos hace la suma (SQL con GROUP BY) y Nova devuelve una tablita corta. Claude usa lo mismo
como herramienta (query_movements): en vez de leer el reporte completo de /rendimiento y sumar "a ojo",
recibe solo el número que se pidió → respuesta exacta y menos tokens.
"""

import re
import shlex
from datetime import date, timedelta

from services.ledger import FLOW_TYPES, GROUPS, INCOME_TYPES
from services.statement_parser import MOV_LABEL, MOV_PLURAL

ALL_TYPES = ("deposit", "withdrawal", "buy", "sell", "dividend", "distribution", "capital_return", "interest",
             "tax", "fee", "other")
WORDS = {
    "dividendos": ("dividend",), "dividendo": ("dividend",),
    "distribuciones": ("distribution",), "distribucion": ("distribution",), "distribución": ("distribution",),
    "fibras": ("distribution",), "fibra": ("distribution",),
    "reembolsos": ("capital_return",), "reembolso": ("capital_return",),
    "intereses": ("interest",), "interes": ("interest",), "interés": ("interest",),
    "ingresos": INCOME_TYPES, "ingreso": INCOME_TYPES,
    "aportaciones": ("deposit",), "aportacion": ("deposit",), "aportación": ("deposit",),
    "depositos": ("deposit",), "depósitos": ("deposit",), "deposito": ("deposit",), "depósito": ("deposit",),
    "retiros": ("withdrawal",), "retiro": ("withdrawal",), "flujos": FLOW_TYPES,
    "compras": ("buy",), "compra": ("buy",), "ventas": ("sell",), "venta": ("sell",),
    "comisiones": ("fee", "buy", "sell"), "comision": ("fee", "buy", "sell"), "comisión": ("fee", "buy", "sell"),
    "impuestos": ("tax",), "impuesto": ("tax",), "isr": ("tax",), "todo": ALL_TYPES, "todos": ALL_TYPES,
}
BY_WORDS = {"mes": "month", "meses": "month", "month": "month", "año": "year", "ano": "year", "años": "year",
            "year": "year", "emisora": "symbol", "emisoras": "symbol", "accion": "symbol", "acción": "symbol",
            "symbol": "symbol", "tipo": "type", "type": "type", "cuenta": "account", "cuentas": "account",
            "account": "account", "dia": "date", "día": "date", "date": "date"}
BY_LABEL = {"month": "mes", "year": "año", "symbol": "emisora", "type": "tipo", "account": "cuenta", "date": "día"}
MAX_ROWS = 40

USAGE = ("Uso: /totales <qué> [emisora] [periodo] [por=…]\n"
         "• qué: dividendos, distribuciones, ingresos, intereses, aportaciones, retiros, compras, ventas, "
         "comisiones, impuestos, todo\n"
         "• periodo: 2026 · 2026-03 · 12m · desde=2026-01-01 hasta=2026-06-30\n"
         "• por: mes, año, emisora, tipo, cuenta (ej. por=mes,emisora)\n"
         "• cuenta=1234 para una sola cuenta\n"
         "Ej.: /totales dividendos FUNO 2026 · /totales ingresos 12m por=mes")


class QueryError(ValueError):
    pass


def parse(text: str, accounts: list[str] | None = None, today: date | None = None) -> dict:
    """Texto del comando → {types, symbol, account, since, until, by, fees}."""
    today = today or date.today()
    try:
        tokens = shlex.split(text or "")
    except ValueError:
        tokens = (text or "").split()
    types: list[str] = []
    q = {"symbol": None, "account": None, "since": "", "until": "", "by": [], "fees": False}
    for tok in tokens:
        low = tok.lower().strip(",")
        if "=" in tok:
            key, val = tok.split("=", 1)
            key = key.lower()
            if key in ("tipo", "tipos", "types", "type"):
                for v in val.split(","):
                    v = v.strip().lower()
                    if v in ALL_TYPES:
                        types.append(v)
                    elif v in WORDS:
                        types += WORDS[v]
                    elif v:
                        raise QueryError(f"No conozco el tipo «{v}».")
            elif key in ("emisora", "symbol", "simbolo", "símbolo"):
                q["symbol"] = val.strip() or None
            elif key in ("cuenta", "account"):
                q["account"] = _match_account(val, accounts)
            elif key in ("desde", "since"):
                q["since"] = _iso(val, "desde")
            elif key in ("hasta", "until"):
                q["until"] = _iso(val, "hasta")
            elif key in ("por", "by", "group_by"):
                for v in val.split(","):
                    b = BY_WORDS.get(v.strip().lower())
                    if not b:
                        raise QueryError(f"No sé agrupar por «{v}». Usa mes, año, emisora, tipo o cuenta.")
                    q["by"].append(b)
            else:
                raise QueryError(f"No entiendo «{tok}».\n\n{USAGE}")
        elif low in WORDS:
            types += WORDS[low]
            q["fees"] = q["fees"] or low.startswith("comisi")
        elif re.fullmatch(r"(19|20)\d\d", low):
            q["since"], q["until"] = f"{low}-01-01", f"{low}-12-31"
        elif re.fullmatch(r"(19|20)\d\d-(0[1-9]|1[0-2])", low):
            y, m = int(low[:4]), int(low[5:])
            last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
            q["since"], q["until"] = f"{low}-01", f"{low}-{last:02d}"
        elif re.fullmatch(r"\d{1,2}m", low):
            q["since"] = (today - timedelta(days=round(int(low[:-1]) * 30.44))).isoformat()
        elif low in ("hoy",):
            q["since"] = q["until"] = today.isoformat()
        elif re.fullmatch(r"[A-Za-z][A-Za-z0-9&.\-]{0,14}", tok):
            q["symbol"] = tok
        else:
            raise QueryError(f"No entiendo «{tok}».\n\n{USAGE}")
    q["types"] = list(dict.fromkeys(types)) or list(INCOME_TYPES)
    q["fees"] = q["fees"] or ("fee" in q["types"] and set(q["types"]) <= {"fee", "buy", "sell"})
    q["by"] = list(dict.fromkeys(b for b in q["by"] if b in GROUPS))
    return q


def _iso(val: str, what: str) -> str:
    try:
        return date.fromisoformat(val.strip()).isoformat()
    except ValueError:
        raise QueryError(f"Fecha «{what}» inválida: usa AAAA-MM-DD.") from None


def _match_account(val: str, accounts: list[str] | None) -> str:
    val = val.strip()
    if not accounts:
        return val
    exact = [a for a in accounts if a.lower() == val.lower()]
    if exact:
        return exact[0]
    hits = [a for a in accounts if val.lower() in a.lower()]
    if len(hits) == 1:
        return hits[0]
    raise QueryError(f"No encontré una sola cuenta con «{val}». Tus cuentas: {', '.join(accounts) or '(ninguna)'}")


def _money(x: float) -> str:
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def _title(q: dict, today: date) -> str:
    t = q["types"]
    if q["fees"]:
        what = "Comisiones"
    elif set(t) == set(INCOME_TYPES):
        what = "Ingresos (dividendos, distribuciones, reembolsos e intereses)"
    elif set(t) == set(ALL_TYPES):
        what = "Todos los movimientos"
    else:
        what = " + ".join(MOV_PLURAL.get(x, x) for x in t)
        what = what[:1].upper() + what[1:]
    parts = [what]
    if q["symbol"]:
        parts.append(q["symbol"].upper())
    if q["account"]:
        parts.append(q["account"])
    if q["since"] or q["until"]:
        parts.append(f"{q['since'] or 'inicio'} a {q['until'] or 'hoy'}")
    else:
        parts.append("todo el historial")
    if q["by"]:
        parts.append("por " + ", ".join(BY_LABEL[b] for b in q["by"]))
    return "🧮 " + " · ".join(parts)


def totals_text(ledger, q: dict, today: date | None = None) -> str:
    today = today or date.today()
    if not ledger.has_data():
        return "Aún no tengo movimientos. Mándame tus estados de cuenta (PDF) y los anoto."
    rows = ledger.totals(q["types"], symbol=q["symbol"], account=q["account"], since=q["since"],
                         until=q["until"], by=q["by"])
    field = "commission" if q["fees"] else "amount"
    if q["fees"]:                       # comisiones = movimientos "fee" + comisión de compras/ventas
        fee_rows = ledger.totals(("fee",), symbol=q["symbol"], account=q["account"], since=q["since"],
                                 until=q["until"], by=q["by"])
        rows = ledger.totals(("buy", "sell"), symbol=q["symbol"], account=q["account"],
                             since=q["since"], until=q["until"], by=q["by"])
        merged: dict[tuple, dict] = {}
        for r in rows:
            k = tuple(r.get(b) for b in q["by"]) + (r["currency"],)
            if r["commission"]:
                merged[k] = {**r, "value": r["commission"]}
        for r in fee_rows:
            k = tuple(r.get(b) for b in q["by"]) + (r["currency"],)
            m = merged.setdefault(k, {**r, "value": 0.0, "n": 0})
            m["value"] += r["amount"]
            m["n"] = m.get("n", 0) + r["n"]
        rows = sorted(merged.values(), key=lambda r: tuple(str(r.get(b) or "") for b in q["by"]))
    else:
        for r in rows:
            r["value"] = r[field] or 0.0
    rows = [r for r in rows if r["n"]]
    head = _title(q, today)
    if not rows:
        return head + "\nNo hay movimientos con esos filtros."

    lines, labels = [], []
    for r in rows[:MAX_ROWS]:
        keys = []
        for b in q["by"]:
            v = r.get(b) or "—"
            if b == "type":
                v = MOV_LABEL.get(v, v)
            elif b == "symbol":
                v = v.replace(".MX", "")
            keys.append(str(v)[:18])
        labels.append("  ".join(keys) or "Total")
    width = max(len(x) for x in labels)
    vw = max(len(_money(r["value"])) for r in rows[:MAX_ROWS])
    for label, r in zip(labels, rows[:MAX_ROWS]):
        tax = f" · ISR {_money(r['tax'])}" if r.get("tax") and not q["fees"] else ""
        lines.append(f"{label:<{width}}  {_money(r['value']):>{vw}} {r['currency']} ({r['n']}){tax}")
    if len(rows) > MAX_ROWS:
        lines.append(f"… y {len(rows) - MAX_ROWS} filas más (filtra por fecha o emisora)")

    totals: dict[str, list[float]] = {}
    for r in rows:
        t = totals.setdefault(r["currency"], [0.0, 0, 0.0])
        t[0] += r["value"]
        t[1] += r["n"]
        t[2] += r.get("tax") or 0.0
    foot = [f"Total {cur}: {_money(v)} en {n} movimiento(s)" + (f" · ISR retenido {_money(tx)}"
                                                                  if tx and not q["fees"] else "")
            for cur, (v, n, tx) in totals.items()]
    note = ""
    if set(q["types"]) & {"distribution", "capital_return"}:
        note = "\nReembolsos de capital no pagan ISR; las distribuciones de FIBRAs traen la retención en «ISR»."
    if len(totals) > 1:
        note += "\nMontos en su moneda original (no se suman pesos con dólares)."
    return head + "\n```\n" + "\n".join(lines) + "\n```\n" + "\n".join(foot) + note


def tool_command(types=None, symbol=None, account=None, since=None, until=None, group_by=None) -> str:
    """Arma el comando /totales a partir de los parámetros de la herramienta de Claude."""
    parts = ["/totales"]
    if types:
        parts.append("tipo=" + ",".join(types if isinstance(types, list) else [types]))
    if symbol:
        parts.append(shlex.quote(f"emisora={symbol}"))
    if account:
        parts.append(shlex.quote(f"cuenta={account}"))
    if since:
        parts.append(f"desde={since}")
    if until:
        parts.append(f"hasta={until}")
    if group_by:
        parts.append("por=" + ",".join(group_by if isinstance(group_by, list) else [group_by]))
    return " ".join(parts)
