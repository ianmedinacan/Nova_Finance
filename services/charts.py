"""
services/charts.py
------------------
Gráficas de Nova con estilo de app financiera (tema claro), en formato vertical
para que se vean bien en el celular (1080 × 1350 px).

  - performance_card(): /grafica — valor, rendimiento vs S&P 500 e IPC, datos rápidos.
  - distribution_card(): /distribucion — pastel por sector + renta fija + efectivo.
  - risk_card():         /riesgo — score 0-100, qué lo mueve, VaR/CVaR, beta, inflación.
  - frontier_card():     /frontera — frontera eficiente de Markowitz y pesos sugeridos.
  - portfolio_card():    /portafolio — todas las cuentas consolidadas en una sola vista.
  - performance_real_card(): /rendimiento — TIR, comparación justa, meses, ingresos y ventas.

Tipografía: Inter (licencia SIL OFL, incluida en assets/fonts).
Colores de las series: paleta categórica validada para daltonismo, en orden fijo
y siempre el mismo color para la misma cosa (la renta fija siempre es violeta).
"""

from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker as mt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib import font_manager as fm  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Polygon  # noqa: E402

from config import settings  # noqa: E402

_FONTS = settings.BASE_DIR / "assets" / "fonts"
_loaded = False


def _fonts() -> tuple[str, str]:
    """Registra Inter; si no está, usa la fuente por defecto."""
    global _loaded
    if not _loaded:
        for f in _FONTS.glob("*.ttf"):
            try:
                fm.fontManager.addfont(str(f))
            except Exception:
                pass
        _loaded = True
    names = {f.name for f in fm.fontManager.ttflist}
    body = "Inter" if "Inter" in names else "DejaVu Sans"
    display = "Inter Display" if "Inter Display" in names else body
    return body, display


T = dict(bg="#eef2f7", card="#ffffff", border="#e3e8ef", ink="#0f172a", ink2="#64748b", ink3="#94a3b8",
         grid="#eef1f5", line="#2563eb", sp="#f47230", ipc="#00b894", good="#0e9f4f", good_bg="#e6f6ec",
         bad="#dc2626", bad_bg="#fdecec", chip="#f1f5f9", chip_on="#0f172a", tile="#f6f8fb")

# Paleta categórica (orden fijo) y colores fijos por categoría.
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#ec4647"]
FIXED_COLOR = "#6a4ce2"       # renta fija: siempre violeta
CASH_COLOR = "#94a3b8"        # efectivo: gris
OTHER_COLOR = "#cbd5e1"
SECTOR_ORDER = ["Tecnología", "Financiero", "ETF / fondos", "Consumo básico", "Consumo discrecional",
                "Comunicaciones", "Industrial", "Salud", "Energía", "Materiales", "Bienes raíces",
                "Servicios públicos", "Otro / sin dato"]
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
X0, XW = 0.085, 0.83          # margen izquierdo y ancho útil de la tarjeta


def money(x: float) -> str:
    return f"${x:,.0f}"


def _rbox(fig, x, y, w, h, color, r=0.02, edge="none", z=-5):
    fig.patches.append(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
                                      transform=fig.transFigure, facecolor=color, edgecolor=edge, lw=1, zorder=z))


def _card(title: str):
    body, display = _fonts()
    plt.rcParams["font.family"] = body
    fig = plt.figure(figsize=(7.2, 9.0), dpi=150)
    fig.patch.set_facecolor(T["bg"])
    _rbox(fig, 0.035, 0.03, 0.93, 0.94, T["card"], r=0.035, edge=T["border"], z=-10)
    fig.patches.append(FancyBboxPatch((X0, 0.912), 0.022, 0.0176, boxstyle="circle,pad=0",
                                      transform=fig.transFigure, facecolor=T["line"], edgecolor="none"))
    fig.text(X0 + 0.035, 0.915, f"{settings.ASSISTANT_NAME}  ·  {title}", fontsize=11, color=T["ink2"],
             fontweight="medium")
    d = date.today()
    fig.text(0.915, 0.915, f"{d.day} {MESES[d.month - 1]} {d.year}", fontsize=10, color=T["ink3"], ha="right")
    return fig, display


def _hero(fig, display, value: float, y=0.835):
    hero = fig.text(X0, y, money(value), fontsize=40, color=T["ink"], fontfamily=display, fontweight="bold")
    bb = hero.get_window_extent(renderer=fig.canvas.get_renderer()).transformed(fig.transFigure.inverted())
    fig.text(bb.x1 + 0.015, y + 0.007, "MXN", fontsize=13, color=T["ink3"], fontweight="medium")


def _tile(fig, display, x, y, w, h, label, big, small="", small_color=None, big_color=None, big_size=14.5,
          small_top=False):
    _rbox(fig, x, y, w, h, T["tile"], r=0.02)
    fig.text(x + 0.02, y + h - 0.03, label, fontsize=9.5, color=T["ink2"])
    fig.text(x + 0.02, y + 0.018, big, fontsize=big_size, color=big_color or T["ink"], fontweight="bold",
             fontfamily=display if big_size > 16 else None)
    if small:   # small_top: junto a la etiqueta (para cifras grandes que no dejan espacio abajo)
        fig.text(x + w - 0.02, (y + h - 0.03) if small_top else (y + 0.021), small, fontsize=8.5 if small_top else 9.5,
                 ha="right", color=small_color or (T["ink3"] if small_top else T["ink2"]), fontweight="semibold")


def _footer(fig, text):
    fig.text(0.5, 0.045, text, fontsize=8, color=T["ink3"], ha="center")


def _save(fig, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, facecolor=T["bg"])
    plt.close(fig)
    return out


# ======================================================================
#   /grafica
# ======================================================================
def performance_card(perf: dict, total_mxn: float, day_mxn: float | None, day_pct: float | None,
                     usd_rate: float | None, usd_chg: float | None, days: int, out: Path,
                     has_fixed: bool = False) -> Path:
    fig, display = _card("Mi portafolio")
    _hero(fig, display, total_mxn)

    vals = perf["portfolio"]
    gain = perf["value"][-1] - perf["value"][0]
    pct = vals[-1]
    up = gain >= 0
    period = ("1M" if days <= 31 else "3M" if days <= 92 else "6M" if days <= 183 else "1A")
    human = {"1M": "el último mes", "3M": "los últimos 3 meses", "6M": "los últimos 6 meses",
             "1A": "el último año"}[period]
    pill = f"{'▲' if up else '▼'} {money(abs(gain))}  ({pct:+.1f}%)"
    _rbox(fig, X0, 0.782, 0.335, 0.036, T["good_bg"] if up else T["bad_bg"], r=0.018)
    fig.text(X0 + 0.02, 0.7925, pill, fontsize=12, color=T["good"] if up else T["bad"], fontweight="semibold")
    fig.text(X0 + 0.355, 0.7925, f"tus acciones en {human}", fontsize=10.5, color=T["ink2"])
    if has_fixed:
        fig.text(X0, 0.762, "El total incluye tu renta fija y efectivo", fontsize=8.5, color=T["ink3"])

    cx = X0
    for lab in ("1M", "3M", "6M", "1A"):
        on = lab == period
        _rbox(fig, cx, 0.705, 0.085, 0.034, T["chip_on"] if on else T["chip"], r=0.017)
        fig.text(cx + 0.0425, 0.7165, lab, fontsize=10.5, ha="center", color="white" if on else T["ink2"],
                 fontweight="semibold" if on else "medium")
        cx += 0.1

    # ---- gráfica
    ax = fig.add_axes([X0 - 0.005, 0.37, 0.66, 0.31])
    ax.set_facecolor(T["card"])
    xs = mdates.date2num(perf["days"])
    series = [("Tú", vals, T["line"], True)]
    for lab, col in (("S&P 500", T["sp"]), ("IPC", T["ipc"])):
        if lab in perf["bench"]:
            series.append((lab, perf["bench"][lab], col, False))
    allv = [v for _, ser, _, _ in series for v in ser if v is not None]
    lo, hi = min(allv), max(allv)
    padv = (hi - lo) * 0.12 or 1
    ax.set_ylim(lo - padv, hi + padv)
    ax.set_xlim(xs[0], xs[-1])
    # relleno suave bajo tu línea
    grad = np.linspace(0.22, 0.0, 256).reshape(-1, 1)
    rgba = np.zeros((256, 1, 4))
    rgba[..., :3] = matplotlib.colors.to_rgb(T["line"])
    rgba[..., 3] = grad
    pts = [(x, v) for x, v in zip(xs, vals) if v is not None]
    im = ax.imshow(rgba, extent=[xs[0], xs[-1], lo - padv, max(v for _, v in pts)], aspect="auto",
                   zorder=1, origin="upper")
    im.set_clip_path(Polygon(pts + [(pts[-1][0], lo - padv), (pts[0][0], lo - padv)], closed=True,
                             transform=ax.transData))
    for lab, ser, col, me in reversed(series):
        p = [(x, v) for x, v in zip(xs, ser) if v is not None]
        if not p:
            continue
        px, py = zip(*p)
        ax.plot(px, py, color=col, lw=3 if me else 1.6, alpha=1 if me else 0.9, zorder=3 if me else 2,
                solid_capstyle="round", solid_joinstyle="round")
    ax.scatter([xs[-1]], [vals[-1]], s=90, color=T["line"], zorder=5, edgecolors=T["card"], linewidths=3)
    ax.axhline(0, color=T["ink3"], lw=0.8, ls=(0, (2, 3)), zorder=1)
    for sp_ in ax.spines.values():
        sp_.set_visible(False)
    ax.set_yticks([])
    ax.tick_params(axis="x", colors=T["ink3"], length=0, labelsize=9, pad=8)
    span = perf["days"][-1] - perf["days"][0]
    if span.days > 75:
        ax.xaxis.set_major_locator(mdates.MonthLocator(interval=1 if span.days < 200 else 2))
        ax.xaxis.set_major_formatter(mt.FuncFormatter(lambda x, _: MESES[mdates.num2date(x).month - 1].capitalize()))
    else:
        ax.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, span.days // 4)))
        ax.xaxis.set_major_formatter(mt.FuncFormatter(
            lambda x, _: f"{mdates.num2date(x).day} {MESES[mdates.num2date(x).month - 1]}"))
    # etiquetas tipo pastilla al final de cada línea
    ends = sorted([[ser[-1], ser[-1], lab, col, me] for lab, ser, col, me in series if ser[-1] is not None],
                  key=lambda e: e[0])
    gap = (hi - lo + 2 * padv) * 0.1
    for i in range(1, len(ends)):
        if ends[i][0] - ends[i - 1][0] < gap:
            ends[i][0] = ends[i - 1][0] + gap
    for y, actual, lab, col, me in ends:
        ax.annotate(f" {lab}  {actual:+.1f}% ", xy=(xs[-1], actual), xytext=(14, (y - actual) / gap * 22),
                    textcoords="offset points", va="center", fontsize=10 if me else 9,
                    fontweight="bold" if me else "semibold", color="white" if me else col,
                    bbox=dict(boxstyle="round,pad=0.35,rounding_size=0.8", fc=col if me else T["card"],
                              ec=col, lw=1.2), annotation_clip=False)

    # ---- contra el mercado
    fig.text(X0, 0.305, "Contra el mercado", fontsize=12, color=T["ink"], fontweight="semibold")
    tw = (XW - 0.02) / 2
    for i, lab in enumerate(("S&P 500", "IPC")):
        b = perf["bench"].get(lab)
        x = X0 + i * (tw + 0.02)
        if not b or b[-1] is None:
            _tile(fig, display, x, 0.19, tw, 0.095, f"vs {lab}", "—")
            continue
        dv = pct - b[-1]
        good = dv >= 0
        _tile(fig, display, x, 0.19, tw, 0.095, f"vs {lab}", f"{dv:+.1f} pts",
              "le ganas ✓" if good else "debajo", T["good"] if good else T["bad"],
              big_color=T["good"] if good else T["bad"], big_size=19)

    # ---- datos rápidos
    tw3 = (XW - 0.04) / 3
    best = max(perf.get("by_symbol", {}).items(), key=lambda kv: kv[1], default=None)
    stats = [
        ("Hoy", (("+" if (day_mxn or 0) >= 0 else "−") + money(abs(day_mxn))) if day_mxn is not None else "—",
         f"{day_pct:+.1f}%" if day_pct is not None else "",
         T["good"] if (day_mxn or 0) >= 0 else T["bad"]),
        ("Mejor", best[0].replace(".MX", "") if best else "—", f"{best[1]:+.1f}%" if best else "",
         T["good"] if best and best[1] >= 0 else T["bad"]),
        ("Dólar", f"${usd_rate:.2f}" if usd_rate else "—", f"{usd_chg:+.1f}%" if usd_chg is not None else "",
         T["ink2"]),
    ]
    for i, (lab, big, small, col) in enumerate(stats):
        _tile(fig, display, X0 + i * (tw3 + 0.02), 0.075, tw3, 0.09, lab, big, small, col)
    _footer(fig, "Simula tus posiciones de hoy · en pesos · datos de Yahoo Finance · no es asesoría financiera")
    return _save(fig, out)


# ======================================================================
#   /distribucion
# ======================================================================
def _slice_colors(names: list[str]) -> dict[str, str]:
    """Color fijo por categoría (no por tamaño), para que no cambie entre gráficas."""
    colors, used = {}, set()
    for n in names:
        if n == "Renta fija":
            colors[n] = FIXED_COLOR
        elif n == "Efectivo":
            colors[n] = CASH_COLOR
        elif n == "Otros":
            colors[n] = OTHER_COLOR
    for n in names:
        if n in colors:
            continue
        idx = SECTOR_ORDER.index(n) if n in SECTOR_ORDER else len(SECTOR_ORDER)
        slot = idx % len(PALETTE)
        while PALETTE[slot] in used:
            slot = (slot + 1) % len(PALETTE)
        colors[n] = PALETTE[slot]
        used.add(PALETTE[slot])
    return colors


def distribution_card(r: dict, out: Path) -> Path:
    fig, display = _card("Distribución")
    total = r["total"]
    _hero(fig, display, total, y=0.84)
    sub = [f"{r['n']} acciones/ETFs"] if r["n"] else []
    if r["n_fixed"]:
        sub.append(f"{r['n_fixed']} de renta fija")
    fig.text(X0, 0.8, " · ".join(sub) or "Tu portafolio", fontsize=10.5, color=T["ink2"])

    # ---- por tipo de activo: barra segmentada delgada + leyenda con cifras
    fig.text(X0, 0.745, "Por tipo de activo", fontsize=12, color=T["ink"], fontweight="semibold")
    class_colors = {"Acciones": T["line"], "Renta fija": FIXED_COLOR, "Efectivo": CASH_COLOR}
    x = X0
    for i, (name, v) in enumerate(r["classes"]):
        w = XW * v / total
        gap = 0.004 if i < len(r["classes"]) - 1 else 0
        _rbox(fig, x, 0.71, max(w - gap, 0.003), 0.022, class_colors[name], r=0.006, z=-4)
        x += w
    cx = X0
    for name, v in r["classes"]:
        fig.patches.append(FancyBboxPatch((cx, 0.678), 0.014, 0.0112, boxstyle="round,pad=0,rounding_size=0.003",
                                          transform=fig.transFigure, facecolor=class_colors[name], edgecolor="none"))
        t = fig.text(cx + 0.022, 0.677, f"{name}  {v / total * 100:.0f}%", fontsize=10, color=T["ink"],
                     fontweight="medium")
        bb = t.get_window_extent(renderer=fig.canvas.get_renderer()).transformed(fig.transFigure.inverted())
        cx = bb.x1 + 0.04

    # ---- pastel (dona) por sector + renta fija + efectivo
    fig.text(X0, 0.625, "Por sector", fontsize=12, color=T["ink"], fontweight="semibold")
    items = list(r["sectors"])
    if len(items) > 7:
        rest = sum(v for _, v in items[6:])
        items = items[:6] + [("Otros", rest)]
    names = [n for n, _ in items]
    colors = _slice_colors(names)
    ax = fig.add_axes([X0 - 0.03, 0.235, 0.44, 0.38])
    wedges, _ = ax.pie([v for _, v in items], colors=[colors[n] for n in names], startangle=90, counterclock=False,
                       wedgeprops=dict(width=0.34, edgecolor=T["card"], linewidth=2.5))
    ax.set_aspect("equal")
    top_name, top_v = items[0]
    ax.text(0, 0.1, f"{top_v / total * 100:.0f}%", ha="center", va="center", fontsize=24, fontweight="bold",
            color=T["ink"], fontfamily=display)
    ax.text(0, -0.2, top_name, ha="center", va="center", fontsize=9.5, color=T["ink2"])

    # leyenda con porcentaje y monto (para leer cifras exactas)
    ly = 0.575
    step = min(0.044, 0.3 / max(1, len(items)))
    for n, v in items:
        fig.patches.append(FancyBboxPatch((0.5, ly + 0.002), 0.016, 0.0128, boxstyle="round,pad=0,rounding_size=0.004",
                                          transform=fig.transFigure, facecolor=colors[n], edgecolor="none"))
        fig.text(0.528, ly, n, fontsize=10, color=T["ink"], fontweight="medium")
        fig.text(0.915, ly, f"{v / total * 100:.1f}%", fontsize=10, color=T["ink"], ha="right", fontweight="semibold")
        fig.text(0.915, ly - 0.018, money(v), fontsize=8.5, color=T["ink3"], ha="right")
        ly -= step

    # ---- datos rápidos
    tw3 = (XW - 0.04) / 3
    top = r["weights"][0] if r["weights"] else None
    tiles = [
        ("Mayor posición", top[0].replace(".MX", "") if top else "—", f"{top[1]:.0f}%" if top else "",
         T["bad"] if top and top[1] > settings.RISK_MAX_POSITION_PCT else T["ink2"]),
        ("En dólares", f"{r['usd_pct']:.0f}%", "del total", T["ink2"]),
        ("Renta fija rinde", f"{r['fixed_avg_rate']:.1f}%" if r.get("fixed_avg_rate") else "—",
         "anual prom." if r.get("fixed_avg_rate") else "", T["ink2"]),
    ]
    for i, (lab, big, small, col) in enumerate(tiles):
        _tile(fig, display, X0 + i * (tw3 + 0.02), 0.115, tw3, 0.09, lab, big, small, col)
    warn = ""
    if top and top[1] > settings.RISK_MAX_POSITION_PCT:
        warn = f"⚠ {top[0]} pesa más de tu límite de {settings.RISK_MAX_POSITION_PCT:g}%  ·  "
    fig.text(X0, 0.09, warn + "La renta fija es un valor estimado con su tasa.", fontsize=8.5, color=T["ink3"])
    _footer(fig, "Datos de Yahoo Finance y tus estados de cuenta · no es asesoría financiera")
    return _save(fig, out)


# ======================================================================
#   /riesgo  — score 0-100 y sus métricas
# ======================================================================
BAND_COLORS = [(20, "#0e9f4f"), (40, "#00a37a"), (60, "#e0a100"), (80, "#f47230"), (101, "#dc2626")]


def _band_color(score: float) -> str:
    for lim, c in BAND_COLORS:
        if score < lim:
            return c
    return BAND_COLORS[-1][1]


def _pct(x, nd=1, sign=False):
    if x is None:
        return "—"
    return f"{x * 100:+.{nd}f}%" if sign else f"{x * 100:.{nd}f}%"


def _money_s(x):
    return "—" if x is None else (f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}")


def _stress_tile(r: dict):
    st = [s for s in r.get("stress") or [] if s["ret"] < 0]
    if not st:
        return ("Peor caída histórica", "—", "sin datos de estrés", T["ink2"])
    w = min(st, key=lambda s: s["ret"])
    short = w["name"].split(" (")[0]
    return (f"Si se repite: {short}", _money_s(w["mxn"]), f"{_pct(w['ret'])} · S&P {_pct(w['spx'])}", T["ink2"])


def risk_card(r: dict, out: Path) -> Path:
    from matplotlib.patches import Wedge
    fig, display = _card("Riesgo")
    sc = r["score"]
    score = sc["score"]
    col = _band_color(score)

    # ---- medidor semicircular
    ax = fig.add_axes([0.23, 0.69, 0.54, 0.215])
    ax.set_xlim(-1.15, 1.15)
    ax.set_ylim(-0.32, 1.1)
    ax.set_aspect("equal")
    ax.axis("off")
    R0, W = 1.0, 0.17
    ax.add_patch(Wedge((0, 0), R0, 0, 180, width=W, facecolor=T["grid"], edgecolor="none"))
    for lim, _c in BAND_COLORS[:-1]:                       # marcas de las 5 zonas
        a = np.deg2rad(180 - lim * 1.8)
        ax.plot([np.cos(a) * (R0 - W - 0.03), np.cos(a) * (R0 - W - 0.075)],
                [np.sin(a) * (R0 - W - 0.03), np.sin(a) * (R0 - W - 0.075)], color=T["ink3"], lw=1.2,
                solid_capstyle="round")
    ang = 180 - max(score, 1.2) * 1.8
    ax.add_patch(Wedge((0, 0), R0, ang, 180, width=W, facecolor=col, edgecolor="none"))
    a = np.deg2rad(ang)
    ax.add_patch(plt.Circle((np.cos(a) * (R0 - W / 2), np.sin(a) * (R0 - W / 2)), W * 0.62,
                            facecolor=T["card"], edgecolor=col, lw=3, zorder=5))
    ax.text(0, 0.2, f"{score:.0f}", ha="center", va="center", fontsize=50, fontweight="bold",
            color=T["ink"], fontfamily=display)
    ax.text(0, -0.13, sc["label"], ha="center", va="center", fontsize=14, fontweight="semibold", color=col)
    ax.text(-R0 + W / 2, -0.1, "0", ha="center", fontsize=9, color=T["ink3"])
    ax.text(R0 - W / 2, -0.1, "100", ha="center", fontsize=9, color=T["ink3"])
    fig.text(0.5, 0.672, f"Score de riesgo · {money(r['total'])} MXN analizados", ha="center", fontsize=10,
             color=T["ink2"])

    # ---- qué lo mueve: barras delgadas 0-100, un solo tono
    fig.text(X0, 0.622, "Qué lo mueve", fontsize=12, color=T["ink"], fontweight="semibold")
    fig.text(0.915, 0.622, "0 – 100 · peso en el score", fontsize=8.5, color=T["ink3"], ha="right")
    parts = sorted(sc["parts"], key=lambda p: -p["weight"])
    y = 0.588
    bx, bw = 0.40, 0.375
    for p in parts:
        fig.text(X0, y - 0.004, p["name"], fontsize=10, color=T["ink"])
        fig.text(X0, y - 0.022, p.get("detail", ""), fontsize=8.5, color=T["ink3"])
        _rbox(fig, bx, y - 0.002, bw, 0.011, T["grid"], r=0.0055, z=-4)
        if p["score"] > 0.5:
            _rbox(fig, bx, y - 0.002, max(bw * p["score"] / 100, 0.011), 0.011, _band_color(p["score"]),
                  r=0.0055, z=-3)
        fig.text(0.915, y - 0.004, f"{p['score']:.0f}", fontsize=10.5, color=T["ink"], ha="right",
                 fontweight="semibold")
        fig.text(0.915, y - 0.022, f"peso {p['weight'] * 100:.0f}%", fontsize=8.5, color=T["ink3"], ha="right")
        y -= 0.046

    # ---- tiles 3 × 2
    v21, tot = r["var"]["95_21"], r["total"]
    rl = r.get("real")
    tiles = [
        ("Pérdida probable 1 mes", _money_s(-v21["hist"][0] * tot), f"VaR 95% · {_pct(v21['hist'][0])}", T["ink2"]),
        ("Mes muy malo (CVaR)", _money_s(-v21["hist"][1] * tot), f"promedio del 5% peor · {_pct(v21['hist'][1])}",
         T["ink2"]),
        _stress_tile(r),
        ("Rendimiento esperado", _pct(r["capm_expected"]), f"CAPM · alfa {_pct(r['alpha'], 1, True)}/año", T["ink2"]),
        ("Sharpe", f"{r['sharpe']:.2f}" if r.get("sharpe") is not None else "—",
         f"tasa libre {_pct(r['rf'], 2)}", T["ink2"]),
        ("vs inflación México", _pct(rl["expected_real"], 1, True) if rl else "—",
         (f"real esperado · prob. {_pct(rl['p_beat'], 0)}" if rl else "falta BANXICO_TOKEN"), T["ink2"]),
    ]
    tw = (XW - 0.04) / 3
    for i, (lab, big, small, scol) in enumerate(tiles):
        cx = X0 + (i % 3) * (tw + 0.02)
        cy = 0.2 if i < 3 else 0.095
        _rbox(fig, cx, cy, tw, 0.09, T["tile"], r=0.02)
        fig.text(cx + 0.018, cy + 0.06, lab, fontsize=8.8, color=T["ink2"])
        fig.text(cx + 0.018, cy + 0.03, big, fontsize=14.5, color=T["ink"], fontweight="bold")
        fig.text(cx + 0.018, cy + 0.012, small, fontsize=7.6, color=scol, fontweight="medium")
    _footer(fig, f"{r['T']} días de historia, en pesos · S&P 500 y CETES (Banxico) · no es asesoría financiera")
    return _save(fig, out)


# ======================================================================
#   /frontera — Markowitz
# ======================================================================
def frontier_card(r: dict, out: Path) -> Path:
    mk = r["markowitz"]
    fig, display = _card("Frontera eficiente")
    rf = r["rf"]
    cur_v, cur_r = mk["current"]
    ms_v, ms_r = mk["maxsharpe"]
    mv_v, mv_r = mk["minvar"]
    s_now, s_max = mk["sharpe_current"] or 0, mk["sharpe_max"] or 0

    # ---- titular
    if mk.get("same_return_vol") is not None and mk["same_return_vol"] < cur_v - 0.002:
        head = f"−{(cur_v - mk['same_return_vol']) * 100:.1f} pts de volatilidad"
        sub = f"posibles con el mismo rendimiento esperado ({_pct(cur_r)})"
    else:
        head = "Estás sobre la frontera"
        sub = "no hay combinación con menos riesgo para tu mismo rendimiento"
    fig.text(X0, 0.845, head, fontsize=28, color=T["ink"], fontweight="bold", fontfamily=display)
    fig.text(X0, 0.81, sub, fontsize=10.5, color=T["ink2"])

    # ---- gráfica riesgo vs rendimiento
    C_NOW, C_MS, C_MV = PALETTE[1], PALETTE[0], PALETTE[2]
    ax = fig.add_axes([X0 + 0.045, 0.43, XW - 0.06, 0.34])
    ax.set_facecolor(T["card"])
    fr = np.array(mk["frontier"])
    vols, mus, syms = np.array(mk["vol_i"]), np.array(mk["mu"]), mk["symbols"]
    xmax = max(vols.max(), cur_v, fr[:, 0].max()) * 1.12
    # línea del mercado de capitales (CETES -> máximo Sharpe)
    ax.plot([0, xmax * 100], [rf * 100, (rf + s_max * xmax) * 100], color=T["ink3"], lw=1, ls=(0, (4, 3)),
            zorder=1)
    ax.plot(fr[:, 0] * 100, fr[:, 1] * 100, color=T["line"], lw=2, zorder=2, solid_capstyle="round")
    ax.scatter(vols * 100, mus * 100, s=36, color=T["ink3"], edgecolor=T["card"], lw=1.5, zorder=3)
    halo = dict(boxstyle="round,pad=0.15", facecolor=T["card"], edgecolor="none", alpha=0.9)
    # Etiquetas de cada acción sin encimarse: se prueba abajo, arriba, derecha e izquierda (en fracción del eje)
    # contra los puntos destacados, sus etiquetas y las etiquetas ya puestas.
    y_lo = min(float(mus.min()), mv_r, rf) * 100
    y_hi = max(float(mus.max()), cur_r, ms_r) * 100
    yspan = (y_hi - y_lo) or 1.0

    def nx(v):
        return v * 100 / (xmax * 100)

    def ny(m_):
        return (m_ * 100 - y_lo) / yspan

    CH, LH = 0.0105, 0.05                                  # ancho por letra y alto de una etiqueta
    taken = []
    for (v, m_), lab, side in (((mv_v, mv_r), "Mín. varianza", "left"), ((ms_v, ms_r), "Máx. Sharpe", "left"),
                               ((cur_v, cur_r), "Tu portafolio", "right")):
        x, y = nx(v), ny(m_)
        taken.append((x - 0.02, y - 0.03, x + 0.02, y + 0.03))
        wl = len(lab) * CH * 1.15
        taken.append((x - 0.015 - wl, y, x - 0.015, y + LH) if side == "left" else (x + 0.015, y - LH / 2, x + 0.015 + wl, y + LH / 2))

    def free(b):
        return all(b[2] <= t[0] or b[0] >= t[2] or b[3] <= t[1] or b[1] >= t[3] for t in taken)

    for v, m_, s in zip(vols, mus, syms):
        lab = s.replace(".MX", "")
        x, y, wl = nx(v), ny(m_), len(lab) * CH
        options = [((0, -13), "center", (x - wl / 2, y - 0.012 - LH, x + wl / 2, y - 0.012)),
                   ((0, 7), "center", (x - wl / 2, y + 0.012, x + wl / 2, y + 0.012 + LH)),
                   ((7, -3), "left", (x + 0.012, y - LH / 2, x + 0.012 + wl, y + LH / 2)),
                   ((-7, -3), "right", (x - 0.012 - wl, y - LH / 2, x - 0.012, y + LH / 2))]
        off, ha, b = next((o for o in options if free(o[2])), options[0])
        taken.append(b)
        ax.annotate(lab, (v * 100, m_ * 100), xytext=off, textcoords="offset points", fontsize=8, color=T["ink2"],
                    ha=ha, bbox=halo, zorder=4)
    for (v, m_), c, lab, off, ha in (((mv_v, mv_r), C_MV, "Mín. varianza", (-9, 7), "right"),
                                     ((ms_v, ms_r), C_MS, "Máx. Sharpe", (-9, 7), "right"),
                                     ((cur_v, cur_r), C_NOW, "Tu portafolio", (10, -4), "left")):
        ax.scatter([v * 100], [m_ * 100], s=110, color=c, edgecolor=T["card"], lw=2.2, zorder=5)
        ax.annotate(lab, (v * 100, m_ * 100), xytext=off, textcoords="offset points", fontsize=9.5, ha=ha,
                    color=T["ink"], fontweight="semibold", zorder=6, bbox=halo)
    ax.scatter([0], [rf * 100], s=30, color=T["ink3"], zorder=4)
    ax.annotate("CETES", (0, rf * 100), xytext=(5, -11), textcoords="offset points", fontsize=8, color=T["ink3"])
    ax.set_xlim(-0.5, xmax * 100)
    lo = min(mus.min(), rf, fr[:, 1].min()) * 100
    hi = max(mus.max(), fr[:, 1].max(), cur_r) * 100
    ax.set_ylim(lo - (hi - lo) * 0.1, hi + (hi - lo) * 0.14)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"):
        ax.spines[sp].set_color(T["border"])
    ax.grid(True, color=T["grid"], lw=1)
    ax.set_axisbelow(True)
    ax.tick_params(colors=T["ink3"], labelsize=8.5, length=0)
    ax.xaxis.set_major_formatter(mt.FuncFormatter(lambda x, _: f"{x:.0f}%"))
    ax.yaxis.set_major_formatter(mt.FuncFormatter(lambda x, _: f"{x:.0f}%"))
    ax.set_xlabel("Riesgo (volatilidad anual)", fontsize=9, color=T["ink2"], labelpad=6)
    ax.set_ylabel("Rendimiento esperado anual", fontsize=9, color=T["ink2"], labelpad=6)

    # ---- tabla de pesos: hoy vs máximo Sharpe vs mínima varianza
    rows = sorted(zip(syms, mk["w_current"], mk["w_maxsharpe"], mk["w_minvar"]), key=lambda x: -x[1])
    if len(rows) > 6:
        rest = rows[6:]
        rows = rows[:6] + [("Otras", sum(x[1] for x in rest), sum(x[2] for x in rest), sum(x[3] for x in rest))]
    cols_x = [0.53, 0.70, 0.88]
    ty = 0.352
    fig.text(X0, ty, "Pesos (solo acciones)", fontsize=11.5, color=T["ink"], fontweight="semibold")
    rend = fig.canvas.get_renderer()
    for x, lab, c in zip(cols_x, ("Hoy", "Máx. Sharpe", "Mín. varianza"), (C_NOW, C_MS, C_MV)):
        tt = fig.text(x + 0.035, ty, lab, fontsize=9, color=T["ink2"], ha="right")
        x0 = tt.get_window_extent(renderer=rend).transformed(fig.transFigure.inverted()).x0
        fig.patches.append(FancyBboxPatch((x0 - 0.02, ty + 0.002), 0.012, 0.0096, boxstyle="circle,pad=0",
                                          transform=fig.transFigure, facecolor=c, edgecolor="none"))
    y = ty - 0.034
    step = min(0.03, 0.2 / len(rows))
    for i, (s, a, b, c) in enumerate(rows):
        if i % 2 == 0:
            _rbox(fig, X0 - 0.01, y - 0.009, XW + 0.02, step, T["tile"], r=0.008, z=-4)
        fig.text(X0, y, s.replace(".MX", ""), fontsize=9.5, color=T["ink"], fontweight="medium")
        for x, v, ref in zip(cols_x, (a, b, c), (None, a, a)):
            moved = ref is not None and abs(v - ref) >= 0.05
            txt = f"{'▲ ' if moved and v > ref else '▼ ' if moved else ''}{v * 100:.0f}%"
            fig.text(x + 0.035, y, txt, fontsize=9.5, ha="right", fontweight="semibold" if ref is None else "normal",
                     color=T["ink"] if not moved else (T["good"] if v > ref else T["bad"]))
        y -= step

    # ---- tiles
    tw = (XW - 0.04) / 3
    cv = r.get("min_cvar")
    tiles = [("Sharpe hoy", f"{s_now:.2f}", f"posible {s_max:.2f}"),
             ("Volatilidad", _pct(cur_v), f"mínima {_pct(mv_v)}"),
             ("CVaR diario", _pct(cv["cvar_current"], 2) if cv else "—",
              f"mínimo {_pct(cv['cvar_min'], 2)}" if cv else "")]
    for i, (lab, big, small) in enumerate(tiles):
        _tile(fig, display, X0 + i * (tw + 0.02), 0.095, tw, 0.075, lab, big, small, big_size=14)
    fig.text(X0, 0.072, f"Sin ventas en corto, máximo {mk['cap'] * 100:.0f}% por acción. Rendimientos esperados: "
             "50% histórico + 50% CAPM.", fontsize=8, color=T["ink3"])
    _footer(fig, "Referencia matemática con datos históricos · no es recomendación de compra o venta")
    return _save(fig, out)


# ======================================================================
#   /portafolio — todas las cuentas consolidadas en una tarjeta
# ======================================================================
def _signed(x: float) -> str:
    return ("+" if x >= 0 else "−") + money(abs(x))


def _trunc(text: str, n: int) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def portfolio_card(c: dict, out: Path) -> Path:
    """c = portfolio.consolidate(...)"""
    fig, display = _card("Portafolio")
    rend = fig.canvas.get_renderer()
    tot = c["total"] or 0.0
    _hero(fig, display, tot)

    # ---- línea bajo el total: dólares + hoy
    x = X0
    if c.get("usd"):
        tt = fig.text(x, 0.8, f"≈ US${c['usd']:,.0f}", fontsize=11, color=T["ink2"])
        x = tt.get_window_extent(renderer=rend).transformed(fig.transFigure.inverted()).x1 + 0.025
    if c.get("day"):
        up = c["day"] >= 0
        lab = f"{'▲' if up else '▼'} {_signed(c['day'])}  ({c['day_pct']:+.2f}%) hoy"
        tt = fig.text(x + 0.012, 0.8, lab, fontsize=10.5, fontweight="semibold", color=T["good"] if up else T["bad"])
        bb = tt.get_window_extent(renderer=rend).transformed(fig.transFigure.inverted())
        _rbox(fig, bb.x0 - 0.012, bb.y0 - 0.006, bb.width + 0.024, bb.height + 0.012,
              T["good_bg"] if up else T["bad_bg"], r=0.012, z=-4)

    # ---- barra de composición
    parts = [("Acciones y ETFs", c["equity"], PALETTE[0]), ("Renta fija", c["fixed_total"], FIXED_COLOR),
             ("Efectivo", c["cash_total"], CASH_COLOR)]
    parts = [p for p in parts if p[1] > 0]
    by, bh, gap = 0.748, 0.016, 0.003
    if tot > 0 and parts:
        x = X0
        usable = XW - gap * (len(parts) - 1)
        for i, (_, v, col) in enumerate(parts):
            w = max(usable * v / tot, 0.006)
            _rbox(fig, x, by, w, bh, col, r=0.006 if len(parts) == 1 or i in (0, len(parts) - 1) else 0.0, z=-3)
            x += w + gap
        lx = X0
        for name, v, col in parts:
            fig.patches.append(FancyBboxPatch((lx, 0.719), 0.012, 0.0096, boxstyle="circle,pad=0",
                                              transform=fig.transFigure, facecolor=col, edgecolor="none"))
            share = v / tot * 100
            txt = f"{share:.1f}%" if (share < 1 or 99.5 <= share < 100) else f"{share:.0f}%"
            tt = fig.text(lx + 0.02, 0.717, f"{name}  {txt}",
                          fontsize=9.5, color=T["ink"])
            lx = tt.get_window_extent(renderer=rend).transformed(fig.transFigure.inverted()).x1 + 0.035

    # ---- datos rápidos
    tw = (XW - 0.04) / 3
    pnl, ppct = c.get("pnl"), c.get("pnl_pct")
    tiles = [("Invertido (costo)", money(c["cost"]) if c.get("cost") else "—", "", None, None),
             ("Ganancia total", _signed(pnl) if pnl is not None else "—",
              f"{ppct:+.1f}%" if ppct is not None else "", None,
              None if pnl is None else (T["good"] if pnl >= 0 else T["bad"])),
             ("Posiciones", f"{len(c['rows'])}" + (f" + {len(c['fixed'])} RF" if c["fixed"] else ""),
              f"{len(c['accounts'])} cuenta{'s' if len(c['accounts']) != 1 else ''}", None, None)]
    for i, (lab, big, small, scol, bcol) in enumerate(tiles):
        _tile(fig, display, X0 + i * (tw + 0.02), 0.6, tw, 0.085, lab, big, small,
              small_color=bcol or scol, big_color=bcol, big_size=14.5)

    # ---- tabla de posiciones
    rows = list(c["rows"])
    if len(rows) > 10:
        rest = rows[9:]
        rows = rows[:9] + [{"symbol": f"Otras ({len(rest)})", "name": "", "qty": None,
                            "value": sum(r["value"] for r in rest), "weight": sum(r["weight"] for r in rest),
                            "pnl_pct": None, "day_pct": None}]
    fixed = c["fixed"][:4]
    n_lines = len(rows) + (1 + len(fixed) if fixed else 0) + (1 if c["cash"] else 0) + (1 if rows else 0)
    top, bottom = 0.555, 0.085
    rh = min(0.046, (top - bottom - 0.03) / max(n_lines, 1))
    show_names = rh >= 0.037
    COL = dict(qty=0.40, val=0.565, bar0=0.59, bar1=0.665, w=0.725, pnl=0.835, day=0.915)
    fig.text(X0, top, "Posiciones", fontsize=12, color=T["ink"], fontweight="semibold")
    y = top - 0.032
    hdr = dict(fontsize=8.5, color=T["ink3"])
    for key, lab in (("qty", "Títulos"), ("val", "Valor"), ("w", "Peso"), ("pnl", "Ganancia"), ("day", "Hoy")):
        fig.text(COL[key], y, lab, ha="right", **hdr)
    fig.text(X0, y, "Emisora", **hdr)
    y -= rh * 0.75
    maxw = max([r["weight"] for r in rows] + [f["weight"] for f in fixed] + [1.0])

    def pct_txt(x_, v, bold=False):
        if v is None:
            fig.text(x_, yy, "—", ha="right", fontsize=10, color=T["ink3"])
            return
        col = T["good"] if v > 0.05 else (T["bad"] if v < -0.05 else T["ink2"])
        arrow = "▲ " if v > 0.05 else ("▼ " if v < -0.05 else "")
        fig.text(x_, yy, f"{arrow}{abs(v):.1f}%", ha="right", fontsize=10, color=col,
                 fontweight="semibold" if bold else "normal")

    def weight_bar(w, col):
        _rbox(fig, COL["bar0"], yy + 0.002, COL["bar1"] - COL["bar0"], 0.007, T["grid"], r=0.0035, z=-4)
        if w > 0:
            _rbox(fig, COL["bar0"], yy + 0.002, max((COL["bar1"] - COL["bar0"]) * w / maxw, 0.007), 0.007, col,
                  r=0.0035, z=-3)
        fig.text(COL["w"], yy, f"{w:.0f}%" if w >= 1 else f"{w:.1f}%", ha="right", fontsize=10, color=T["ink"])

    def stripe(i):
        # franja centrada en la línea de los números (yy + ~0.005 es su centro visual)
        if i % 2 == 0:
            _rbox(fig, X0 - 0.012, yy + 0.004 - rh * 0.48, XW + 0.024, rh * 0.96, T["tile"], r=0.008, z=-6)

    i = 0
    for r in rows:
        yy = y - rh * 0.5
        stripe(i)
        has_sub = show_names and r.get("name") and r["name"] != r["symbol"]
        name_y = yy + (0.007 if has_sub else 0)
        fig.text(X0, name_y, _trunc(r["symbol"].replace(".MX", ""), 12), fontsize=10.5, color=T["ink"],
                 fontweight="semibold")
        if has_sub:
            fig.text(X0, name_y - 0.017, _trunc(r["name"], 26), fontsize=7.8, color=T["ink3"])
        if r.get("qty") is not None:
            q = r["qty"]
            fig.text(COL["qty"], yy, f"{q:,.0f}" if q == int(q) else f"{q:,.4g}", ha="right", fontsize=10,
                     color=T["ink2"])
        fig.text(COL["val"], yy, money(r["value"]), ha="right", fontsize=10, color=T["ink"], fontweight="medium")
        weight_bar(r["weight"], PALETTE[0])
        pct_txt(COL["pnl"], r.get("pnl_pct"), bold=True)
        pct_txt(COL["day"], r.get("day_pct"))
        y -= rh
        i += 1

    if fixed:
        y -= rh * 0.15
        fig.text(X0, y - rh * 0.5, "Renta fija", fontsize=9, color=FIXED_COLOR, fontweight="semibold")
        y -= rh * 0.75
        for f in fixed:
            yy = y - rh * 0.5
            stripe(i)
            sub = []
            if f.get("maturity"):
                try:
                    d = date.fromisoformat(f["maturity"])
                    sub.append(f"vence {d.day} {MESES[d.month - 1]} {d.year}")
                except Exception:
                    pass
            name_y = yy + (0.007 if show_names and sub else 0)
            fig.text(X0, name_y, _trunc(f["name"], 22), fontsize=10.5, color=T["ink"], fontweight="semibold")
            if show_names and sub:
                fig.text(X0, name_y - 0.017, " · ".join(sub), fontsize=7.8, color=T["ink3"])
            fig.text(COL["val"], yy, money(f["value"]), ha="right", fontsize=10, color=T["ink"], fontweight="medium")
            weight_bar(f["weight"], FIXED_COLOR)
            if f.get("rate"):
                fig.text(COL["day"], yy, f"{f['rate']:.2f}% anual", ha="right", fontsize=9.5, color=T["ink2"])
            y -= rh
            i += 1

    if c["cash"]:
        yy = y - rh * 0.5
        stripe(i)
        fig.text(X0, yy, "Efectivo", fontsize=10.5, color=T["ink"], fontweight="semibold")
        fig.text(COL["val"], yy, money(c["cash"]), ha="right", fontsize=10, color=T["ink"], fontweight="medium")
        weight_bar(c["cash"] / tot * 100 if tot else 0, CASH_COLOR)

    foot = [f"{len(c['accounts'])} cuenta{'s' if len(c['accounts']) != 1 else ''} consolidada"
            f"{'s' if len(c['accounts']) != 1 else ''}"]
    if c.get("usd_rate"):
        foot.append(f"dólar ${c['usd_rate']:.2f}")
    foot.append("todo en pesos · no es asesoría financiera")
    _footer(fig, " · ".join(foot))
    return _save(fig, out)


# ======================================================================
#   /rendimiento — rendimiento real (TIR), comparación justa, meses, ingresos y ventas
# ======================================================================
BENCH_COLORS = {"S&P 500": "#f47230", "IPC": "#00b894", "CETES": FIXED_COLOR}


def _fmt_date(d) -> str:
    return f"{d.day} {MESES[d.month - 1]} {d.year}"


def performance_real_card(r: dict, out: Path) -> Path:
    fig, display = _card("Rendimiento real")
    rend = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()
    ann = r["days"] >= 90
    main = r["irr"] if ann else r["period_return"]
    up = (r["profit"] or 0) >= 0
    col = T["good"] if up else T["bad"]

    # ---- titular: rendimiento real
    big = "—" if main is None else f"{main * 100:+.1f}%"
    hero = fig.text(X0, 0.835, big, fontsize=40, color=col, fontfamily=display, fontweight="bold")
    bb = hero.get_window_extent(renderer=rend).transformed(inv)
    fig.text(bb.x1 + 0.015, 0.842, "TIR anual" if ann else "en el periodo", fontsize=12, color=T["ink3"],
             fontweight="medium")
    lab = (f"{'▲' if up else '▼'} {_signed(r['profit'])}  de ganancia desde el {_fmt_date(r['start'])}")
    tt = fig.text(X0 + 0.012, 0.8, lab, fontsize=10.5, fontweight="semibold", color=col)
    b2 = tt.get_window_extent(renderer=rend).transformed(inv)
    _rbox(fig, b2.x0 - 0.012, b2.y0 - 0.006, b2.width + 0.024, b2.height + 0.012,
          T["good_bg"] if up else T["bad_bg"], r=0.012, z=-4)

    # ---- datos rápidos
    tw = (XW - 0.04) / 3
    tiles = [("Neto puesto" if not r["withdrawals"] else "Neto", money(r["net_invested"]),
              f"retiros {money(r['withdrawals'])}" if r["withdrawals"] else ""),
             ("Valor hoy", money(r["value_now"]), ""),
             ("Ganancia", _signed(r["profit"]), "")]
    for i, (lab_, big_, small) in enumerate(tiles):
        _tile(fig, display, X0 + i * (tw + 0.02), 0.685, tw, 0.08, lab_, big_, small,
              big_color=(col if i == 2 else None), big_size=14.5, small_top=True)

    # ---- mismo dinero, mismas fechas
    y = 0.645
    fig.text(X0, y, "El mismo dinero, en las mismas fechas, en…", fontsize=12, color=T["ink"],
             fontweight="semibold")
    fig.text(0.915, y, "TIR anual" if ann else "rend. del periodo", fontsize=8.5, color=T["ink3"], ha="right")
    rows = [("Tu portafolio", main, r["value_now"], PALETTE[0])]
    for name, b in r["bench"].items():
        rows.append((name, b["irr"] if ann else b["period_return"], b["value"], BENCH_COLORS.get(name, OTHER_COLOR)))
    vals = [abs(v or 0) for _, v, _, _ in rows] or [1]
    vmax = max(vals) or 1
    x_mid, half = 0.53, 0.2
    y -= 0.042
    for name, v, value, c in rows:
        fig.text(X0, y, name, fontsize=10.5, color=T["ink"], fontweight="semibold" if name == "Tu portafolio" else
                 "normal")
        fig.text(X0 + 0.235, y, money(value), fontsize=9.5, color=T["ink2"], ha="right")
        _rbox(fig, x_mid - half, y + 0.001, 2 * half, 0.011, T["grid"], r=0.0055, z=-5)
        if v is not None:
            w = max(half * abs(v) / vmax, 0.006)
            x0 = x_mid if v >= 0 else x_mid - w
            _rbox(fig, x0, y + 0.001, w, 0.011, c, r=0.0055, z=-3)
        fig.patches.append(FancyBboxPatch((x_mid - 0.0008, y - 0.004), 0.0016, 0.021, boxstyle="square,pad=0",
                                          transform=fig.transFigure, facecolor=T["ink3"], edgecolor="none", zorder=2))
        fig.text(0.915, y, "—" if v is None else f"{v * 100:+.1f}%", fontsize=10.5, ha="right",
                 color=T["ink"], fontweight="semibold" if name == "Tu portafolio" else "normal")
        y -= 0.036
    if not r["bench"]:
        fig.text(X0, y + 0.01, "(sin datos de mercado para comparar)", fontsize=9, color=T["ink3"])

    # ---- rendimiento por mes del año
    months = r["months"]
    y_top = y - 0.012
    if months:
        fig.text(X0, y_top, f"{r['today'].year} por mes", fontsize=12, color=T["ink"], fontweight="semibold")
        fig.text(0.915, y_top, f"año {r['twr_ytd']:+.1f}%", fontsize=11, ha="right", fontweight="semibold",
                 color=T["good"] if r["twr_ytd"] >= 0 else T["bad"])
        ax = fig.add_axes([X0, y_top - 0.165, XW, 0.135])
        ax.set_facecolor(T["card"])
        xs = np.arange(len(months))
        vs = np.array([m_["pct"] for m_ in months])
        colors = [T["good"] if v >= 0 else T["bad"] for v in vs]
        bars = ax.bar(xs, vs, width=0.62, color=colors, zorder=3)
        for b_, m_ in zip(bars, months):
            if m_.get("partial"):
                b_.set_alpha(0.45)
                b_.set_hatch("///")
                b_.set_edgecolor(T["card"])
        ax.axhline(0, color=T["border"], lw=1, zorder=2)
        lim = max(abs(vs).max(), 1) * 1.35
        ax.set_ylim(-lim, lim)
        for x_, v in zip(xs, vs):
            lbl = f"{v:+.1f}" if abs(v) >= 0.05 else "0.0"
            ax.text(x_, v + (lim * 0.06 if v >= 0 else -lim * 0.06), lbl, ha="center",
                    va="bottom" if v >= 0 else "top", fontsize=7.4, color=T["ink2"])
        ax.set_xticks(xs, [("hoy*" if m_.get("partial") else m_["label"]) for m_ in months])
        ax.tick_params(axis="x", colors=T["ink3"], labelsize=8, length=0)
        ax.set_yticks([])
        for sp_ in ax.spines.values():
            sp_.set_visible(False)
        ytd = r.get("bench_ytd") or {}
        if ytd:
            fig.text(X0, y_top - 0.212, "En el año:  " + "   ·   ".join(f"{k} {v:+.1f}%" for k, v in ytd.items()),
                     fontsize=9, color=T["ink2"])
        y_box = y_top - 0.232
    else:
        y_box = y_top - 0.01

    # ---- ingresos y ventas
    bw = (XW - 0.02) / 2
    bh = min(0.155, y_box - 0.072)
    if bh > 0.08:
        inc, rz = r["income"], r["realized"]
        bt = inc["by_type"]
        for i, (title, lines) in enumerate([
            ("Ingresos · 12 meses", [("Dividendos", bt["dividend"]), ("Distribuciones FIBRA", bt["distribution"]),
                                     ("Intereses", bt["interest"]), ("Reembolsos de capital", bt["capital_return"]),
                                     ("ISR retenido", -inc["tax"])]),
            (f"Ventas {rz['year']}", [("Ganancia realizada", rz["gain"]), ("ISR estimado (10%)", -rz["isr_est"]),
                                       ("Comisiones", -rz["fees"])])]):
            bx = X0 + i * (bw + 0.02)
            _rbox(fig, bx, y_box - bh, bw, bh, T["tile"], r=0.02)
            fig.text(bx + 0.02, y_box - 0.028, title, fontsize=10, color=T["ink"], fontweight="semibold")
            ly = y_box - 0.054
            shown = [(k, v) for k, v in lines if abs(v) >= 0.005] or [("Sin movimientos aún", None)]
            for k, v in shown[:4]:
                fig.text(bx + 0.02, ly, k, fontsize=8.8, color=T["ink2"])
                if v is not None:
                    fig.text(bx + bw - 0.02, ly, (f"−${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"), fontsize=9,
                             color=T["ink"], ha="right", fontweight="medium")
                ly -= 0.0215
    n_st = sum(a["statements"] for a in r["accounts"])
    _footer(fig, f"Desde {_fmt_date(r['start'])} · {n_st} estado{'s' if n_st != 1 else ''} de cuenta · "
                 "TIR = considera cuándo metiste y sacaste dinero · no es asesoría fiscal")
    return _save(fig, out)
