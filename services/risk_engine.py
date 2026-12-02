"""
services/risk_engine.py
-----------------------
Motor de riesgo cuantitativo de tu portafolio (todo medido en PESOS).

Qué calcula (numpy + scipy, ~1-5 s en el VPS):
  - Volatilidad anual (histórica) y GARCH(1,1): la volatilidad "de hoy" y su
    pronóstico a 1 mes, comparadas con su nivel de largo plazo.
  - VaR y CVaR al 95% y 99%, a 1 día y 1 mes, con tres métodos:
      histórico, normal (paramétrico) y Monte Carlo con colas gruesas (t de Student).
  - CAPM contra el S&P 500 en pesos: beta, alfa de Jensen, rendimiento esperado,
    Sharpe. Tracking error y ratio de información contra el S&P 500.
  - Inflación de México (INPC): rendimiento real de 12 meses y probabilidad de
    ganarle a la inflación el próximo año.
  - Markowitz: frontera eficiente (sin cortos, con tope por acción), portafolio de
    mínima varianza y de máximo Sharpe, y qué tan lejos está el tuyo de la frontera.
  - Portafolio de mínimo CVaR (programación lineal de Rockafellar-Uryasev).
  - Contribución de cada acción al riesgo total.
  - Estrés: cómo le iría a tu portafolio de HOY en caídas históricas.
  - Score de riesgo 0-100 con su desglose.

Supuestos (se muestran al usuario):
  - Se usan las cantidades que tienes HOY en todo el periodo histórico.
  - La renta fija se trata como libre de volatilidad, rindiendo su tasa.
  - Covarianza con contracción de Ledoit-Wolf (más estable con pocos datos).
  - Rendimientos esperados = 50% histórico + 50% implícito por CAPM (más estable).
No es asesoría financiera: son métricas para que decidas.
"""

import math
import time
from datetime import date, timedelta

import numpy as np
from scipy import optimize, signal, stats

from config import settings
from services.market_data import MarketDataError

TRADING_DAYS = 252
MONTH = 21
SPX, IPC, USD = "^GSPC", "^MXX", "MXN=X"

STRESS_WINDOWS = [
    ("COVID (feb–mar 2020)", date(2020, 2, 19), date(2020, 3, 23)),
    ("Inflación y alzas de tasas (2022)", date(2022, 1, 3), date(2022, 10, 12)),
    ("Caída por aranceles (abr 2025)", date(2025, 4, 2), date(2025, 4, 8)),
]


# ======================================================================
#   Utilidades numéricas (puras, testeables)
# ======================================================================
def ledoit_wolf(X: np.ndarray) -> tuple[np.ndarray, float]:
    """Covarianza con contracción hacia la identidad escalada (Ledoit & Wolf 2004).
    Misma fórmula que sklearn.covariance.LedoitWolf. X: T×n rendimientos."""
    X = X - X.mean(axis=0)
    t, n = X.shape
    emp = X.T @ X / t
    if n == 1:
        return emp, 0.0
    X2 = X ** 2
    emp_trace = X2.sum(axis=0) / t
    mu = emp_trace.sum() / n
    beta_ = (X2.T @ X2).sum()
    delta_ = ((X.T @ X) ** 2).sum() / t ** 2
    beta = 1.0 / (n * t) * (beta_ / t - delta_)
    delta = (delta_ - 2.0 * mu * emp_trace.sum() + n * mu ** 2) / n
    beta = min(beta, delta)
    shrink = 0.0 if beta == 0 else beta / delta
    return (1 - shrink) * emp + shrink * mu * np.eye(n), float(shrink)


def garch11(r: np.ndarray) -> dict | None:
    """GARCH(1,1) con verosimilitud normal. r: rendimientos diarios (decimales)."""
    r = np.asarray(r, float)
    if len(r) < 150:
        return None
    eps = (r - r.mean()) * 100.0                       # en % para estabilidad numérica
    var0 = eps.var()

    e2 = eps ** 2

    def variances(omega, alpha, beta):
        # σ²_t = ω + α ε²_{t-1} + β σ²_{t-1}  (recursión lineal -> filtro IIR, sin ciclos en Python)
        x = omega + alpha * e2[:-1]
        rest, _ = signal.lfilter([1.0], [1.0, -beta], x, zi=[beta * var0])
        return np.concatenate([[var0], rest])

    def nll(p):
        omega, alpha, beta = p
        if omega <= 0 or alpha < 0 or beta < 0 or alpha + beta >= 0.999:
            return 1e10
        s2 = variances(omega, alpha, beta)
        return 0.5 * np.sum(np.log(2 * np.pi * s2) + e2 / s2)

    best = None
    for a0, b0 in ((0.05, 0.90), (0.10, 0.85), (0.03, 0.95)):
        x0 = [var0 * (1 - a0 - b0), a0, b0]
        res = optimize.minimize(nll, x0, method="Nelder-Mead",
                                options={"xatol": 1e-7, "fatol": 1e-7, "maxiter": 4000})
        if best is None or res.fun < best.fun:
            best = res
    omega, alpha, beta = best.x
    if not (omega > 0 and alpha >= 0 and beta >= 0 and alpha + beta < 0.999):
        return None
    s2 = variances(omega, alpha, beta)[-1]
    next_var = omega + alpha * e2[-1] + beta * s2                 # σ² de mañana
    lr_var = omega / (1 - alpha - beta)
    persist = alpha + beta
    month_var = sum(lr_var + persist ** h * (next_var - lr_var) for h in range(MONTH))
    k = math.sqrt(TRADING_DAYS) / 100.0
    return {"omega": float(omega), "alpha": float(alpha), "beta": float(beta), "persistence": float(persist),
            "vol_now": math.sqrt(next_var) * k, "vol_long": math.sqrt(lr_var) * k,
            "vol_month": math.sqrt(month_var / MONTH) * k,
            "half_life": math.log(0.5) / math.log(persist) if 0 < persist < 1 else None}


def hist_var_cvar(returns: np.ndarray, level: float) -> tuple[float, float]:
    """VaR y CVaR históricos como PÉRDIDA positiva (fracción)."""
    losses = -np.asarray(returns, float)
    var = float(np.quantile(losses, level))
    tail = losses[losses >= var]
    return var, float(tail.mean() if len(tail) else var)


def normal_var_cvar(mu: float, sigma: float, level: float) -> tuple[float, float]:
    z = stats.norm.ppf(level)
    var = -(mu - z * sigma)
    cvar = -(mu - sigma * stats.norm.pdf(z) / (1 - level))
    return float(var), float(cvar)


def mc_returns(w: np.ndarray, mu: np.ndarray, cov: np.ndarray, horizon: int, sims: int,
               df: float = 5.0, seed: int = 7) -> np.ndarray:
    """Rendimientos simulados del portafolio a `horizon` días con t de Student multivariada."""
    rng = np.random.default_rng(seed)
    L = np.linalg.cholesky(cov * horizon + 1e-12 * np.eye(len(w)))
    z = rng.standard_normal((sims, len(w))) @ L.T
    scale = np.sqrt(rng.chisquare(df, size=(sims, 1)) / (df - 2.0))    # varianza preservada
    return (mu * horizon + z / scale) @ w


def efficient_frontier(mu: np.ndarray, cov: np.ndarray, cap: float, rf: float, points: int = 30) -> dict:
    """Frontera eficiente sin cortos con tope por activo. mu, cov anuales."""
    n = len(mu)
    cap = max(cap, 1.0 / n + 1e-6)
    bounds = [(0.0, cap)] * n
    cons_sum = {"type": "eq", "fun": lambda w: w.sum() - 1}
    w0 = np.full(n, 1.0 / n)

    def vol(w):
        return float(np.sqrt(max(w @ cov @ w, 0.0)))

    mv = optimize.minimize(lambda w: w @ cov @ w, w0, method="SLSQP", bounds=bounds, constraints=[cons_sum],
                           options={"ftol": 1e-12, "maxiter": 500})
    w_mv = np.clip(mv.x, 0, None)
    w_mv /= w_mv.sum()

    def neg_sharpe(w):
        s = vol(w)
        return -(w @ mu - rf) / s if s > 0 else 0.0
    ms = optimize.minimize(neg_sharpe, w0, method="SLSQP", bounds=bounds, constraints=[cons_sum],
                           options={"ftol": 1e-12, "maxiter": 500})
    w_ms = np.clip(ms.x, 0, None)
    w_ms /= w_ms.sum()

    # Rango alcanzable de rendimientos con el tope por activo.
    order = np.argsort(-mu)
    w_max = np.zeros(n)
    left = 1.0
    for i in order:
        take = min(cap, left)
        w_max[i] = take
        left -= take
        if left <= 1e-12:
            break
    r_lo, r_hi = float(w_mv @ mu), float(w_max @ mu)
    front = []
    prev = w_mv
    for target in np.linspace(r_lo, r_hi, points):
        res = optimize.minimize(lambda w: w @ cov @ w, prev, method="SLSQP", bounds=bounds,
                                constraints=[cons_sum, {"type": "eq", "fun": lambda w, t=target: w @ mu - t}],
                                options={"ftol": 1e-12, "maxiter": 500})
        if res.success:
            prev = np.clip(res.x, 0, None)
            front.append((vol(prev), float(prev @ mu)))
    return {"w_minvar": w_mv, "w_maxsharpe": w_ms, "frontier": front,
            "minvar": (vol(w_mv), float(w_mv @ mu)), "maxsharpe": (vol(w_ms), float(w_ms @ mu)), "cap": cap}


def min_cvar(R: np.ndarray, level: float, cap: float) -> tuple[np.ndarray, float] | None:
    """Portafolio de mínimo CVaR (Rockafellar-Uryasev) con programación lineal. R: S×n escenarios."""
    S, n = R.shape
    cap = max(cap, 1.0 / n + 1e-6)
    # variables: w (n), z (1), u (S)
    c = np.concatenate([np.zeros(n), [1.0], np.full(S, 1.0 / ((1 - level) * S))])
    A_ub = np.hstack([-R, -np.ones((S, 1)), -np.eye(S)])          # -R w - z - u <= 0
    b_ub = np.zeros(S)
    A_eq = np.concatenate([np.ones(n), [0.0], np.zeros(S)])[None, :]
    bounds = [(0, cap)] * n + [(None, None)] + [(0, None)] * S
    res = optimize.linprog(c, A_ub=A_ub, b_ub=b_ub, A_eq=A_eq, b_eq=[1.0], bounds=bounds, method="highs")
    if not res.success:
        return None
    return res.x[:n], float(res.fun)


def _lin(x, x0, x1):
    """0..100 lineal entre x0 y x1."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    return float(max(0.0, min(100.0, (x - x0) / (x1 - x0) * 100)))


SCORE_PARTS = [
    # clave, nombre, peso, (x en 0, x en 100), formato
    ("vol", "Volatilidad anual", 0.30, (0.0, 0.35)),
    ("cvar", "CVaR 95% a 1 mes", 0.25, (0.0, 0.25)),
    ("conc", "Concentración", 0.15, (0.0, 0.5)),
    ("beta", "Beta vs S&P 500", 0.10, (0.0, 1.5)),
    ("te", "Tracking error", 0.10, (0.0, 0.20)),
    ("regime", "Volatilidad de hoy (GARCH)", 0.10, (0.6, 1.8)),
]
SCORE_LABELS = [(20, "Muy conservador"), (40, "Conservador"), (60, "Moderado"), (80, "Agresivo"),
                (101, "Muy agresivo")]


def _detail(key: str, v: float) -> str:
    if key in ("vol", "te"):
        return f"{v * 100:.1f}% anual"
    if key == "cvar":
        return f"{v * 100:.1f}% en el 5% de meses peores"
    if key == "conc":
        return f"como {1 / v:.0f} posiciones iguales" if v > 0 else "sin acciones"
    if key == "beta":
        return f"{v:.2f} (1 = se mueve igual que el S&P)"
    if key == "regime":
        return f"{v:.1f}× su nivel normal"
    return ""


def risk_score(values: dict) -> dict:
    """values: vol, cvar (fracciones), conc (HHI), beta, te, regime (vol_now/vol_long)."""
    parts, wsum, total = [], 0.0, 0.0
    for key, name, weight, (x0, x1) in SCORE_PARTS:
        sc = _lin(values.get(key), x0, x1)
        if sc is None:
            continue
        parts.append({"key": key, "name": name, "weight": weight, "score": sc, "value": values.get(key),
                      "detail": _detail(key, values.get(key))})
        wsum += weight
        total += weight * sc
    score = total / wsum if wsum else None
    label = next(lbl for lim, lbl in SCORE_LABELS if score is None or score < lim) if score is not None else "—"
    for p in parts:
        p["contrib"] = p["weight"] * p["score"] / wsum if wsum else 0
    parts.sort(key=lambda p: -p["contrib"])
    return {"score": score, "label": label, "parts": parts}


# ======================================================================
#   Motor
# ======================================================================
class RiskEngine:
    def __init__(self, portfolio, market, fx, banxico):
        self.portfolio = portfolio
        self.market = market
        self.fx = fx
        self.banxico = banxico
        self.last: dict | None = None

    # ---------------------------------------------------------------- datos
    def _closes(self, symbol: str, rng: str) -> tuple[dict, str]:
        h = self.market.history(symbol, rng, ttl=6 * 3600)
        cur = h.currency or ("MXN" if symbol.endswith(".MX") or symbol == IPC else "USD")
        return {b.d: b.c for b in h.bars}, cur

    @staticmethod
    def _matrix(series: list[dict], days: list[date]) -> np.ndarray:
        """Precios alineados (forward-fill). Columnas sin dato al inicio quedan NaN."""
        M = np.full((len(days), len(series)), np.nan)
        for j, s in enumerate(series):
            last = np.nan
            for i, d in enumerate(days):
                if d in s:
                    last = s[d]
                M[i, j] = last
        return M

    def _rf(self) -> tuple[float | None, str]:
        if self.banxico and self.banxico.available:
            try:
                return self.banxico.cetes28() / 100.0, "CETES 28 (Banxico)"
            except Exception as e:
                return None, f"Banxico: {e}"
        return None, "falta BANXICO_TOKEN"

    # ---------------------------------------------------------------- cálculo
    def compute(self) -> dict:
        t0 = time.time()
        from services.portfolio import valuate
        val = valuate(self.portfolio, self.market, self.fx)
        total = val["total"]["mxn"]
        if not total:
            raise ValueError("Tu portafolio está vacío.")
        notes = []

        # ---- posiciones en MXN
        qty: dict[str, float] = {}
        for p in self.portfolio.positions():
            qty[p["symbol"]] = qty.get(p["symbol"], 0) + p["qty"]
        fixed_mxn, cash_mxn = val["total"]["fixed_mxn"], val["total"]["cash_mxn"]
        rated = [(f["value"] * (self.fx.to_mxn(a["currency"]) or 0), f.get("rate"))
                 for a in val["accounts"].values() for f in a.get("fixed", []) if f.get("rate")]
        fixed_rate = (sum(v * r for v, r in rated) / sum(v for v, _ in rated) / 100) if rated else None

        rf, rf_src = self._rf()
        rf_used = rf if rf is not None else (fixed_rate if fixed_rate is not None else 0.0)
        if rf is None:
            notes.append(f"Tasa libre de riesgo: {rf_src}; uso {rf_used * 100:.2f}% "
                         f"({'tasa de tu renta fija' if fixed_rate is not None else 'cero'}).")
        infl = None
        if self.banxico and self.banxico.available:
            try:
                infl = self.banxico.inflation()
            except Exception as e:
                notes.append(f"Inflación: {e}")
        else:
            notes.append("Inflación: falta BANXICO_TOKEN.")

        # ---- históricos (10 años para estrés; el cálculo usa RISK_LOOKBACK_YEARS)
        usd, _ = self._closes(USD, "10y")
        spx, _ = self._closes(SPX, "10y")
        try:
            ipc, _ = self._closes(IPC, "10y")
        except MarketDataError:
            ipc = {}
        syms, series, curs = [], [], []
        for s in qty:
            try:
                ser, cur = self._closes(s, "10y")
            except MarketDataError:
                notes.append(f"{s}: sin historial; no entra al cálculo.")
                continue
            syms.append(s)
            series.append(ser)
            curs.append(cur)
        if not syms and not fixed_mxn:
            raise ValueError("No pude obtener historial de tus acciones.")

        start = date.today() - timedelta(days=int(365.25 * settings.RISK_LOOKBACK_YEARS))
        all_days = sorted({d for s in series + [spx] for d in s})
        days_full = [d for d in all_days if d >= date(2015, 1, 1)]
        P = self._matrix(series + [spx, ipc, usd], days_full)
        usd_col = P[:, -1]
        # todo a pesos
        for j, cur in enumerate(curs + ["USD", "MXN"]):
            if cur == "USD":
                P[:, j] = P[:, j] * usd_col
        Rfull = P[1:, :-1] / P[:-1, :-1] - 1.0
        days_r = days_full[1:]
        n = len(syms)
        R_assets_full, R_spx_full, R_ipc_full = Rfull[:, :n], Rfull[:, n], Rfull[:, n + 1]

        # ventana de cálculo; activos sin historia suficiente -> proxy (S&P o IPC en pesos)
        idx = np.array([d >= start for d in days_r])
        R = R_assets_full[idx].copy()
        r_spx = R_spx_full[idx]
        r_ipc = R_ipc_full[idx]
        for j in range(n):
            col = R[:, j]
            ok = ~np.isnan(col)
            # Huecos (antes de que cotizara, días sin dato) -> índice de referencia en pesos.
            proxy = r_spx if curs[j] == "USD" else (r_ipc if not np.all(np.isnan(r_ipc)) else r_spx)
            if ok.sum() < 120:
                notes.append(f"{syms[j]}: poca historia; uso {'S&P 500' if proxy is r_spx else 'IPC'} como aproximación.")
            R[:, j] = np.where(ok, col, proxy)
        keep = ~np.isnan(r_spx)
        R, r_spx = R[keep], r_spx[keep]
        R = np.nan_to_num(R)
        T = len(R)

        # ---- pesos sobre el TOTAL
        price_mxn = np.array([P[-1, j] for j in range(n)])
        val_assets = np.array([qty[s] for s in syms]) * price_mxn
        val_assets = np.nan_to_num(val_assets)
        total_used = val_assets.sum() + fixed_mxn + cash_mxn
        w = val_assets / total_used
        w_fixed, w_cash = fixed_mxn / total_used, cash_mxn / total_used
        fixed_daily = (fixed_rate if fixed_rate is not None else rf_used) / TRADING_DAYS
        rp = R @ w + w_fixed * fixed_daily
        rf_d = rf_used / TRADING_DAYS

        # ---- covarianza, volatilidad, GARCH
        cov_d, shrink = ledoit_wolf(R) if n else (np.zeros((0, 0)), 0.0)
        mu_hist_d = R.mean(axis=0) if n else np.zeros(0)
        vol_hist = float(rp.std(ddof=1) * math.sqrt(TRADING_DAYS))
        vol_model = float(math.sqrt(max(w @ cov_d @ w, 0)) * math.sqrt(TRADING_DAYS)) if n else 0.0
        g = garch11(rp)

        # ---- CAPM / tracking vs S&P 500 (en pesos)
        ex_p, ex_m = rp - rf_d, r_spx - rf_d
        beta = float(np.cov(ex_p, ex_m, ddof=1)[0, 1] / np.var(ex_m, ddof=1))
        alpha = float((ex_p.mean() - beta * ex_m.mean()) * TRADING_DAYS)
        corr = float(np.corrcoef(rp, r_spx)[0, 1])
        active = rp - r_spx
        te = float(active.std(ddof=1) * math.sqrt(TRADING_DAYS))
        ir = float(active.mean() * TRADING_DAYS / te) if te else None
        ann_p = float((1 + rp).prod() ** (TRADING_DAYS / T) - 1)
        ann_m = float((1 + r_spx).prod() ** (TRADING_DAYS / T) - 1)
        erp = min(max(ann_m - rf_used, 0.03), 0.10)                 # prima de mercado acotada
        capm_exp = rf_used + beta * erp
        sharpe = (ann_p - rf_used) / vol_hist if vol_hist else None
        dd = math.sqrt(float(np.mean(np.minimum(rp - rf_d, 0.0) ** 2))) * math.sqrt(TRADING_DAYS)
        sortino = (ann_p - rf_used) / dd if dd else None

        # ---- VaR / CVaR
        var = {}
        r21 = np.array([(1 + rp[i:i + MONTH]).prod() - 1 for i in range(0, T - MONTH + 1)])
        mu_p_d = float(rp.mean())
        sig_p_d = float(rp.std(ddof=1))
        mc_1 = mc_21 = None
        if n:
            mu_vec = mu_hist_d
            mc_1 = mc_returns(w, mu_vec, cov_d, 1, settings.RISK_MC_SIMS) + w_fixed * fixed_daily
            mc_21 = mc_returns(w, mu_vec, cov_d, MONTH, settings.RISK_MC_SIMS) + w_fixed * fixed_daily * MONTH
        for lvl in (0.95, 0.99):
            for h, hist_r in ((1, rp), (MONTH, r21)):
                key = f"{int(lvl * 100)}_{h}"
                v_h, c_h = hist_var_cvar(hist_r, lvl)
                v_n, c_n = normal_var_cvar(mu_p_d * h, sig_p_d * math.sqrt(h), lvl)
                sim = mc_1 if h == 1 else mc_21
                v_m, c_m = hist_var_cvar(sim, lvl) if sim is not None else (v_n, c_n)
                var[key] = {"hist": (v_h, c_h), "normal": (v_n, c_n), "mc": (v_m, c_m)}

        # ---- inflación
        real = None
        if infl:
            r252 = float((1 + rp[-TRADING_DAYS:]).prod() - 1) if T >= TRADING_DAYS else None
            pi = infl["annual"] / 100
            p_beat = float(1 - stats.norm.cdf((pi - capm_exp) / vol_hist)) if vol_hist else None
            real = {"inflation": pi, "month": infl["month"].isoformat(), "ret_12m": r252,
                    "real_12m": ((1 + r252) / (1 + pi) - 1) if r252 is not None else None,
                    "expected_real": (1 + capm_exp) / (1 + pi) - 1, "p_beat": p_beat}

        # ---- Markowitz, mínimo CVaR y contribución al riesgo (solo la parte de acciones)
        mk = cv = None
        contrib = []
        eq_w = w.sum()
        if n >= 2 and eq_w > 0:
            cov_a = cov_d * TRADING_DAYS
            betas_i = np.array([np.cov(R[:, j], r_spx, ddof=1)[0, 1] / np.var(r_spx, ddof=1) for j in range(n)])
            mu_capm = rf_used + betas_i * erp
            mu_a = np.clip(0.5 * mu_hist_d * TRADING_DAYS + 0.5 * mu_capm, -0.20, 0.40)
            cap = max(0.40, settings.RISK_MAX_POSITION_PCT / 100)
            ef = efficient_frontier(mu_a, cov_a, cap, rf_used)
            wc = w / eq_w
            cur_vol = float(math.sqrt(wc @ cov_a @ wc))
            cur_ret = float(wc @ mu_a)
            fr = sorted(ef["frontier"], key=lambda x: x[1])
            same_ret_vol = None
            for (v1, r1), (v2, r2) in zip(fr, fr[1:]):
                if r1 <= cur_ret <= r2 and r2 > r1:
                    same_ret_vol = v1 + (v2 - v1) * (cur_ret - r1) / (r2 - r1)
                    break
            ms_vol, ms_ret = ef["maxsharpe"]
            mk = {"symbols": syms, "mu": mu_a.tolist(), "vol_i": np.sqrt(np.diag(cov_a)).tolist(),
                  "frontier": fr, "current": (cur_vol, cur_ret), "minvar": ef["minvar"], "maxsharpe": ef["maxsharpe"],
                  "w_current": wc.tolist(), "w_minvar": ef["w_minvar"].tolist(), "w_maxsharpe": ef["w_maxsharpe"].tolist(),
                  "same_return_vol": same_ret_vol,
                  "sharpe_current": (cur_ret - rf_used) / cur_vol if cur_vol else None,
                  "sharpe_max": (ms_ret - rf_used) / ms_vol if ms_vol else None, "cap": ef["cap"]}
            sc = min_cvar(R[-min(T, 750):], 0.95, cap)
            if sc:
                w_cv, cvar_min = sc
                _, cvar_cur = hist_var_cvar(R[-min(T, 750):] @ wc, 0.95)
                cv = {"w": w_cv.tolist(), "cvar_min": cvar_min, "cvar_current": cvar_cur}
            port_var = float(w @ cov_d @ w)
            if port_var > 0:
                rc = w * (cov_d @ w) / port_var
                contrib = sorted(({"symbol": s, "weight": float(w[j]), "risk": float(rc[j])}
                                  for j, s in enumerate(syms)), key=lambda x: -x["risk"])

        # ---- estrés histórico (posiciones de hoy)
        stress = []
        for name, d0, d1 in STRESS_WINDOWS:
            sel = np.array([d0 < d <= d1 for d in days_r])
            if not sel.any():
                continue
            sub = R_assets_full[sel]
            sub_spx, sub_ipc = R_spx_full[sel], R_ipc_full[sel]
            rets, proxied = [], []
            for j in range(n):
                col = sub[:, j]
                if np.isnan(col).mean() > 0.2:
                    col = sub_spx if curs[j] == "USD" else sub_ipc
                    proxied.append(syms[j])
                rets.append(float(np.nanprod(1 + col) - 1))
            days_n = (d1 - d0).days
            port = float(np.dot(w, rets) + w_fixed * (fixed_rate or rf_used) * days_n / 365) if n else 0.0
            stress.append({"name": name, "ret": port, "mxn": port * total_used, "proxied": proxied,
                           "spx": float(np.nanprod(1 + sub_spx) - 1)})

        # ---- score
        hhi = float(np.sum(w ** 2)) if n else 0.0
        score = risk_score({"vol": vol_hist, "cvar": var["95_21"]["hist"][1], "conc": hhi, "beta": beta,
                            "te": te, "regime": (g["vol_now"] / g["vol_long"]) if g and g["vol_long"] else None})

        out = {
            "ts": time.time(), "date": date.today().isoformat(), "secs": round(time.time() - t0, 2),
            "total": total_used, "n": n, "T": T, "lookback_years": settings.RISK_LOOKBACK_YEARS,
            "weights": {"equity": float(w.sum()), "fixed": w_fixed, "cash": w_cash},
            "rf": rf_used, "rf_source": rf_src if rf is not None else "respaldo", "fixed_rate": fixed_rate,
            "vol": vol_hist, "vol_model": vol_model, "shrinkage": shrink, "garch": g,
            "beta": beta, "alpha": alpha, "corr": corr, "te": te, "ir": ir, "ann_return": ann_p,
            "ann_spx": ann_m, "capm_expected": capm_exp, "erp": erp, "sharpe": sharpe, "sortino": sortino,
            "var": var, "real": real, "markowitz": mk, "min_cvar": cv, "contrib": contrib, "stress": stress,
            "hhi": hhi, "score": score, "notes": notes,
        }
        self.last = out
        return out


# ======================================================================
#   Texto para el chat
# ======================================================================
def _p(x, nd=1):
    return "—" if x is None else f"{x * 100:.{nd}f}%"


def _m(x):
    return "—" if x is None else (f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}")


def _low(name: str) -> str:
    """Primera letra en minúscula salvo siglas (CVaR, GARCH...)."""
    w = name.split(" ", 1)
    return name if sum(c.isupper() for c in w[0]) > 1 else name[:1].lower() + name[1:]


def risk_report_text(r: dict) -> str:
    sc = r["score"]
    t = [f"🧭 Score de riesgo: {sc['score']:.0f}/100 — {sc['label']}"]
    t.append("Lo que más lo sube: " + ", ".join(f"{_low(p['name'])} ({p['score']:.0f})" for p in sc["parts"][:3]))
    g = r["garch"]
    t.append(f"\n📉 Volatilidad anual: {_p(r['vol'])}" +
             (f" · hoy (GARCH): {_p(g['vol_now'])} vs normal {_p(g['vol_long'])}" if g else ""))
    v1, v21 = r["var"]["95_1"], r["var"]["95_21"]
    tot = r["total"]
    t.append(f"VaR 95% 1 día: {_p(v1['hist'][0])} ({_m(v1['hist'][0] * tot)}) · CVaR: {_p(v1['hist'][1])}")
    t.append(f"VaR 95% 1 mes: {_p(v21['hist'][0])} ({_m(v21['hist'][0] * tot)}) · CVaR: {_p(v21['hist'][1])} "
             f"({_m(v21['hist'][1] * tot)})")
    t.append(f"  Monte Carlo (colas gruesas) 1 mes: VaR {_p(v21['mc'][0])} · CVaR {_p(v21['mc'][1])}")
    v99 = r["var"]["99_21"]
    t.append(f"  Al 99% 1 mes: VaR {_p(v99['hist'][0])} · CVaR {_p(v99['hist'][1])}")
    t.append(f"\n📈 vs S&P 500 (en pesos): beta {r['beta']:.2f} · correlación {r['corr']:.2f} · "
             f"tracking error {_p(r['te'])}" + (f" · ratio de información {r['ir']:.2f}" if r['ir'] is not None else ""))
    t.append(f"CAPM: alfa {_p(r['alpha'])}/año · rendimiento esperado {_p(r['capm_expected'])} "
             f"(tasa libre {_p(r['rf'], 2)}, {r['rf_source']})")
    t.append(f"Rendimiento anualizado {_p(r['ann_return'])} vs S&P 500 {_p(r['ann_spx'])} · " +
             (f"Sharpe {r['sharpe']:.2f}" if r['sharpe'] is not None else "") +
             (f" · Sortino {r['sortino']:.2f}" if r['sortino'] is not None else ""))
    if r["real"]:
        rl = r["real"]
        t.append(f"\n🇲🇽 Inflación anual {_p(rl['inflation'])} (INPC {rl['month'][:7]}): rendimiento real 12 meses "
                 f"{_p(rl['real_12m'])} · esperado {_p(rl['expected_real'])} · prob. de ganarle a la inflación "
                 f"el próximo año ≈ {_p(rl['p_beat'], 0)}")
    mk = r["markowitz"]
    if mk:
        t.append("\n🎯 Markowitz (solo tus acciones):")
        if mk["same_return_vol"] is not None and mk["same_return_vol"] < mk["current"][0] - 0.002:
            t.append(f"Con el mismo rendimiento esperado ({_p(mk['current'][1])}) la frontera tiene "
                     f"{_p(mk['same_return_vol'])} de volatilidad vs tu {_p(mk['current'][0])}.")
        else:
            t.append("Tu combinación está prácticamente sobre la frontera eficiente.")
        t.append(f"Sharpe tuyo {mk['sharpe_current']:.2f} vs máximo posible {mk['sharpe_max']:.2f} (con tope "
                 f"{mk['cap'] * 100:.0f}% por acción).")
        top = sorted(zip(mk["symbols"], mk["w_maxsharpe"]), key=lambda x: -x[1])[:4]
        t.append("Referencia máximo Sharpe: " + ", ".join(f"{s} {x * 100:.0f}%" for s, x in top if x > 0.01))
    if r["min_cvar"]:
        c = r["min_cvar"]
        t.append(f"Mínimo CVaR diario posible {_p(c['cvar_min'], 2)} vs el tuyo {_p(c['cvar_current'], 2)} (acciones).")
    if r["contrib"]:
        t.append("\n⚖️ Quién aporta el riesgo: " + ", ".join(
            f"{c['symbol']} {c['risk'] * 100:.0f}% (pesa {c['weight'] * 100:.0f}%)" for c in r["contrib"][:4]))
    if r["stress"]:
        t.append("\n🌪 Estrés (tus posiciones de hoy):")
        for s in r["stress"]:
            t.append(f"• {s['name']}: {_p(s['ret'])} ({_m(s['mxn'])}) · S&P 500 en pesos {_p(s['spx'])}")
    t.append(f"\n{r['T']} días de historia ({r['lookback_years']} años) · cálculo {r['secs']} s. "
             "Supone tus cantidades de hoy y la renta fija sin volatilidad. No es asesoría financiera.")
    if r["notes"]:
        t.append("Notas: " + " ".join(r["notes"][:4]))
    return "\n".join(t)
