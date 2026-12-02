"""
services/risk.py
----------------
Distribución y riesgo de tu portafolio (datos, no recomendaciones):
  - Por tipo de activo: acciones, renta fija y efectivo.
  - Por sector (las acciones), con la renta fija y el efectivo como rebanadas propias.
  - Concentración: cuánto pesa cada acción del TOTAL.
  - Exposición al dólar: incluye las acciones del SIC de tu cuenta en pesos y
    cualquier renta fija o efectivo en dólares.
"""

from config import settings
from services.portfolio import money

_SECTOR_ES = {
    "Technology": "Tecnología", "Financial Services": "Financiero", "Consumer Defensive": "Consumo básico",
    "Consumer Cyclical": "Consumo discrecional", "Communication Services": "Comunicaciones",
    "Healthcare": "Salud", "Industrials": "Industrial", "Energy": "Energía", "Basic Materials": "Materiales",
    "Real Estate": "Bienes raíces", "Utilities": "Servicios públicos",
}
FIXED_LABEL = "Renta fija"
CASH_LABEL = "Efectivo"


def analyze(valuation: dict, fx, calendar=None) -> dict:
    items, fixed, cash = [], [], []
    for acct, a in valuation["accounts"].items():
        k = fx.to_mxn(a["currency"]) or 0
        for r in a["rows"]:
            items.append({"symbol": r["symbol"], "mxn": r["value"] * k, "price_cur": r.get("price_currency") or "MXN"})
        for f in a.get("fixed") or []:
            fixed.append({"name": f["name"], "kind": f.get("kind", FIXED_LABEL), "mxn": f["value"] * k,
                          "rate": f.get("rate"), "cur": a["currency"]})
        if a.get("cash"):
            cash.append({"mxn": a["cash"] * k, "cur": a["currency"]})
    eq = sum(i["mxn"] for i in items)
    fx_total = sum(f["mxn"] for f in fixed)
    cash_total = sum(c["mxn"] for c in cash)
    total = eq + fx_total + cash_total
    if not total:
        return {"total": 0}

    by_symbol: dict[str, float] = {}
    for i in items:
        by_symbol[i["symbol"]] = by_symbol.get(i["symbol"], 0) + i["mxn"]
    weights = sorted(((s, v / total * 100) for s, v in by_symbol.items()), key=lambda x: -x[1])

    usd = (sum(i["mxn"] for i in items if i["price_cur"] == "USD")
           + sum(f["mxn"] for f in fixed if f["cur"] == "USD")
           + sum(c["mxn"] for c in cash if c["cur"] == "USD")) / total * 100

    sectors: dict[str, float] = {}
    for s, v in by_symbol.items():
        name = "Otro / sin dato"
        if calendar is not None and calendar.available:
            inf = calendar.info(s)
            if (inf.get("type") or "").upper() in ("ETF", "MUTUALFUND"):
                name = "ETF / fondos"
            else:
                name = _SECTOR_ES.get(inf.get("sector") or "", inf.get("sector") or "Otro / sin dato")
        sectors[name] = sectors.get(name, 0) + v
    if fx_total:
        sectors[FIXED_LABEL] = fx_total
    if cash_total:
        sectors[CASH_LABEL] = cash_total

    fixed_kinds: dict[str, float] = {}
    for f in fixed:
        fixed_kinds[f["kind"]] = fixed_kinds.get(f["kind"], 0) + f["mxn"]
    rated = [f for f in fixed if f["rate"]]
    avg_rate = (sum(f["rate"] * f["mxn"] for f in rated) / sum(f["mxn"] for f in rated)) if rated else None

    flags = [f"{s} pesa {w:.0f}% de tu portafolio" for s, w in weights if w > settings.RISK_MAX_POSITION_PCT]
    return {
        "total": total, "equity": eq, "fixed": fx_total, "cash": cash_total,
        "classes": [(k, v) for k, v in (("Acciones", eq), (FIXED_LABEL, fx_total), (CASH_LABEL, cash_total)) if v > 0],
        "weights": weights, "usd_pct": usd,
        "sectors": sorted(sectors.items(), key=lambda x: -x[1]),          # (nombre, MXN)
        "fixed_kinds": sorted(fixed_kinds.items(), key=lambda x: -x[1]),
        "fixed_avg_rate": avg_rate, "flags": flags,
        "top3": sum(w for _, w in weights[:3]), "n": len(weights), "n_fixed": len(fixed),
    }


def distribution_text(r: dict) -> str:
    if not r.get("total"):
        return "Primero carga tu portafolio (mándame tus estados de cuenta)."
    t = [f"🥧 Distribución — {money(r['total'])} MXN"]
    t.append("Por tipo: " + " · ".join(f"{k} {v / r['total'] * 100:.0f}%" for k, v in r["classes"]))
    t.append("")
    for name, v in r["sectors"]:
        t.append(f"  {name:<22}{v / r['total'] * 100:5.1f}%  {money(v)}")
    if r["fixed_kinds"]:
        t.append("\nRenta fija por tipo: " + " · ".join(f"{k} {money(v)}" for k, v in r["fixed_kinds"]))
        if r["fixed_avg_rate"]:
            t.append(f"Tasa promedio de tu renta fija: {r['fixed_avg_rate']:.2f}% anual")
    return "\n".join(t)


def risk_text(r: dict) -> str:
    if not r.get("total"):
        return "Primero carga tu portafolio (mándame tus estados de cuenta)."
    t = [f"🧭 Revisión de riesgo — {money(r['total'])} MXN"]
    t.append("Por tipo: " + " · ".join(f"{k} {v / r['total'] * 100:.0f}%" for k, v in r["classes"]))
    if r["weights"]:
        t.append("\nConcentración (del total):")
        for s, w in r["weights"][:6]:
            t.append(f"  {s:<11}{w:5.1f}% {'█' * max(1, round(w / 5))}")
        t.append(f"  Las 3 acciones más grandes suman {r['top3']:.0f}%.")
    t.append(f"\nExposición al dólar: {r['usd_pct']:.0f}% · al peso: {100 - r['usd_pct']:.0f}%"
             "\n  (cuenta las acciones del SIC aunque estén en tu cuenta de pesos)")
    if r["flags"]:
        t.append("\n⚠ " + "\n⚠ ".join(r["flags"]) + f" (tu límite: {settings.RISK_MAX_POSITION_PCT:g}%)")
    t.append("\nPor sector: /distribucion · Son datos para que decidas; no es una recomendación.")
    return "\n".join(t)


def risk_oneliner(r: dict) -> str:
    if not r.get("total"):
        return ""
    parts = []
    if r["weights"]:
        top = r["weights"][0]
        parts.append(f"mayor posición {top[0]} {top[1]:.0f}%")
    if r["fixed"]:
        parts.append(f"renta fija {r['fixed'] / r['total'] * 100:.0f}%")
    parts.append(f"dólar {r['usd_pct']:.0f}%")
    line = "🧭 Riesgo: " + " · ".join(parts)
    if r["flags"]:
        line += "\n⚠ " + "; ".join(r["flags"])
    return line
