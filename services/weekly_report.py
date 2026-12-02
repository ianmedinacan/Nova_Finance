"""
services/weekly_report.py
-------------------------
Resúmenes semanales de TU lista de acciones.

  LUNES  (MONDAY_REPORT_TIME, 09:30 por defecto, ya abierto el mercado)
         - Cierre del viernes, apertura del lunes, precio actual y cambio.
         - Cómo les fue la semana anterior.
         - Noticias del fin de semana que pueden mover el mercado y las de
           cada acción + "Qué vigilar esta semana" (IA).

  VIERNES (FRIDAY_REPORT_TIME, 16:00 por defecto, ya cerrado el mercado)
         - Cierre de la semana anterior vs cierre de hoy, máx/mín de la
           semana, tendencia diaria, mejor/peor de tu lista.
         - Noticias clave de la semana + resumen (IA).

Se entrega en el chat del robot, se guarda en reports/*.html y (si
REPORT_BY_EMAIL=true) te llega por correo. Si la PC estaba apagada a la
hora programada, lo genera al encender: el del lunes hasta el martes y el
del viernes hasta el domingo.
"""

import html
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from config import settings
from services.market_data import MarketDataError, monday_of, sparkline, week_stats

_STATE_PATH = settings.DATA_DIR / "report_state.json"
BENCHMARKS = {"^GSPC": "S&P 500", "^IXIC": "Nasdaq", "^MXX": "IPC México"}

_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def fecha_corta(d: date) -> str:
    return f"{_DIAS[d.weekday()]} {d.day} {_MESES[d.month - 1]} {d.year}"


def iso_week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def due_kind(now: datetime, state: dict,
             mon_t: tuple[int, int] | None = None,
             fri_t: tuple[int, int] | None = None) -> str | None:
    """¿Toca algún resumen ahora? (función pura, testeable)"""
    mon_t = mon_t or settings.MONDAY_REPORT_TIME
    fri_t = fri_t or settings.FRIDAY_REPORT_TIME
    wk = iso_week(now.date())
    wd, t = now.weekday(), (now.hour, now.minute)
    if state.get("lunes") != wk and ((wd == 0 and t >= mon_t) or wd == 1):
        return "lunes"
    if state.get("viernes") != wk and ((wd == 4 and t >= fri_t) or wd in (5, 6)):
        return "viernes"
    return None


def _p(x: float | None, nd: int = 2) -> str:
    return "—" if x is None else f"{x:,.{nd}f}"


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:+.1f}%"


@dataclass
class Report:
    kind: str
    title: str
    text: str = ""
    html: str = ""
    path: str = ""
    rows: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    ok_count: int = 0


class WeeklyReporter:
    def __init__(self, watchlist, market, news, brain=None, on_report=None, send_email=None):
        """on_report(report, auto: bool) entrega el reporte a la UI.
        send_email(subject, html, text) -> "" si salió bien."""
        self._watch = watchlist
        self._market = market
        self._news = news
        self._brain = brain
        self._on_report = on_report
        self._send_email = send_email
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._busy = threading.Lock()
        self._attempts: dict[str, int] = {}
        self._next_try = 0.0
        # Lo pone BotCore: f(kind, date) -> (texto, html) con tu portafolio.
        self.portfolio_section = None
        # Lo pone BotCore: f(kind, date) -> (texto, html) con la agenda de la semana.
        self.agenda_section = None

    # ------------------------------------------------------------ programador
    def _state(self) -> dict:
        try:
            return json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _mark(self, kind: str, wk: str):
        st = self._state()
        st[kind] = wk
        _STATE_PATH.write_text(json.dumps(st), encoding="utf-8")

    def start(self):
        if not (settings.MARKET_ENABLED and settings.WEEKLY_REPORTS):
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="weekly-report")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(45)   # deja que el servicio de noticias haga su primera pasada
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:
                print(f"[WeeklyReport] {e}")
            self._stop.wait(30)

    def _tick(self):
        now = datetime.now()
        kind = due_kind(now, self._state())
        if not kind or time.time() < self._next_try:
            return
        wk = iso_week(now.date())
        report = self.build(kind, now)
        tries_key = f"{kind}:{wk}"
        if report.ok_count == 0 and self._watch.symbols():
            # Sin datos (¿sin internet?). Reintenta 3 veces cada 15 min.
            self._attempts[tries_key] = self._attempts.get(tries_key, 0) + 1
            if self._attempts[tries_key] < 3:
                self._next_try = time.time() + 15 * 60
                return
        self._mark(kind, wk)
        self.deliver(report, auto=True)

    # ------------------------------------------------------------ entrega
    def deliver(self, report: Report, auto: bool, email: bool | None = None):
        if self._on_report:
            self._on_report(report, auto)
        want_email = settings.REPORT_BY_EMAIL if email is None else email
        if want_email and auto and self._send_email:
            err = self._send_email(report.title, report.html, report.text)
            if err:
                print(f"[WeeklyReport] {err}")

    def run_now(self, kind: str, email: bool = False) -> Report:
        """Para el chat: genera y entrega en este momento."""
        report = self.build(kind)
        self.deliver(report, auto=False)
        if email and self._send_email:
            err = self._send_email(report.title, report.html, report.text)
            if err:
                report.errors.append(err)
        return report

    # ------------------------------------------------------------ construcción
    def build(self, kind: str, now: datetime | None = None) -> Report:
        with self._busy:
            now = now or datetime.now()
            if kind == "lunes":
                return self._build_monday(now)
            return self._build_friday(now)

    def _fetch(self, symbols: list[str]):
        out, errors = {}, []
        for s in symbols:
            try:
                out[s] = self._market.history(s, "3mo", ttl=120)
            except MarketDataError as e:
                errors.append(f"{s}: {e}")
        return out, errors

    def _ensure_news(self):
        """Si el servicio de noticias aún no corrió (PC recién prendida), revisa ya."""
        try:
            if not self._news.recent(hours=72, min_impact=2, limit=1):
                self._news.scan(alert=False)
        except Exception as e:
            print(f"[WeeklyReport] noticias: {e}")

    # ---------------- LUNES
    def _build_monday(self, now: datetime) -> Report:
        today = now.date()
        mon = monday_of(today)
        prev_mon = mon - timedelta(days=7)
        items = self._watch.items()
        symbols = [i["symbol"] for i in items]
        hist, errors = self._fetch(symbols + list(BENCHMARKS))
        rows = []
        for i in items + [{"symbol": s, "name": n, "bench": True} for s, n in BENCHMARKS.items()]:
            s = i["symbol"]
            h = hist.get(s)
            if not h:
                continue
            if not i.get("bench") and h.name and h.name != s:
                self._watch.set_name(s, h.name)
            before = [b for b in h.bars if b.d < mon]
            this = [b for b in h.bars if b.d >= mon]
            prev_close = before[-1].c if before else None
            open_ = this[0].o if this else None
            price = h.price if h.price is not None else (h.bars[-1].c if h.bars else None)
            pw = week_stats(h.bars, prev_mon)
            rows.append({
                "symbol": s, "name": i.get("name") or h.name, "bench": bool(i.get("bench")),
                "currency": h.currency, "prev_close": prev_close, "open": open_,
                "price": price, "open_day": this[0].d if this else None,
                "chg": (price / prev_close - 1) * 100 if price and prev_close else None,
                "prev_week": pw["change_pct"] if pw else None,
            })

        self._ensure_news()
        market_news = self._news.recent(hours=72, min_impact=3, limit=6)
        ticker_news = {i["symbol"]: self._news.ticker_headlines(i["symbol"], i.get("name", ""),
                                                                hours=96, limit=2)
                       for i in items}

        title = f"📊 Arranque de semana — {fecha_corta(today)}"
        mine = [r for r in rows if not r["bench"]]
        market_open = any(r["open_day"] == today for r in rows)
        ai = self._ai_summary("lunes", rows, market_news, ticker_news)

        # ---------- texto (chat)
        t = [title, ""]
        if not market_open:
            t.append("(Hoy aún no hay operaciones registradas: ¿feriado o mercado sin abrir?)")
        if mine:
            t.append("Tus acciones (vs cierre de la semana pasada):")
            t.append(self._table_monday(mine))
        else:
            t.append("Tu lista está vacía. Agrega acciones con: /agregar AAPL WALMEX.MX")
        bench = [r for r in rows if r["bench"]]
        if bench:
            t.append("Referencias: " + " · ".join(f"{r['name']} {_pct(r['chg'])}" for r in bench))
        pf_text, pf_html = self._pf("lunes", today)
        if pf_text:
            t += ["", pf_text]
        if ai:
            t += ["", "🔎 Qué vigilar esta semana:", ai]
        if market_news:
            t += ["", "📰 Noticias que pueden mover el mercado:"]
            t += [self._news_line(n) for n in market_news]
        tn = [(s, ns) for s, ns in ticker_news.items() if ns]
        if tn:
            t += ["", "🗞 De tus acciones:"]
            for s, ns in tn:
                t += [f"{s}: {n.title} ({n.source})" for n in ns]
        if errors:
            t += ["", "Sin datos: " + ", ".join(e.split(":")[0] for e in errors)]
        text = "\n".join(t)

        report = Report("lunes", title, text=text, rows=rows, errors=errors,
                        ok_count=len([r for r in mine]))
        report.html = self._html_monday(title, rows, ai, market_news, ticker_news, errors,
                                        market_open, pf_html)
        report.path = self._save(report, today)
        return report

    @staticmethod
    def _table_monday(rows: list[dict]) -> str:
        head = f"{'Símbolo':<11}{'Cierre ant':>11}{'Apertura':>10}{'Actual':>10}{'Var':>7}{'Sem.ant':>8}"
        lines = [head]
        for r in rows:
            lines.append(f"{r['symbol'][:10]:<11}{_p(r['prev_close']):>11}{_p(r['open']):>10}"
                         f"{_p(r['price']):>10}{_pct(r['chg']):>7}{_pct(r['prev_week']):>8}")
        return "```\n" + "\n".join(lines) + "\n```"

    # ---------------- VIERNES
    def _build_friday(self, now: datetime) -> Report:
        today = now.date()
        mon = monday_of(today)
        items = self._watch.items()
        symbols = [i["symbol"] for i in items]
        hist, errors = self._fetch(symbols + list(BENCHMARKS))
        rows = []
        for i in items + [{"symbol": s, "name": n, "bench": True} for s, n in BENCHMARKS.items()]:
            s = i["symbol"]
            h = hist.get(s)
            if not h:
                continue
            if not i.get("bench") and h.name and h.name != s:
                self._watch.set_name(s, h.name)
            st = week_stats(h.bars, mon)
            if not st:
                errors.append(f"{s}: sin operaciones esta semana")
                continue
            rows.append({"symbol": s, "name": i.get("name") or h.name, "bench": bool(i.get("bench")),
                         "currency": h.currency, **st, "spark": sparkline(st["closes"])})

        self._ensure_news()
        week_hours = (now - datetime.combine(mon, datetime.min.time())).total_seconds() / 3600 + 12
        market_news = self._news.recent(hours=week_hours, min_impact=4, limit=6)
        ticker_news = {i["symbol"]: self._news.ticker_headlines(i["symbol"], i.get("name", ""),
                                                                hours=week_hours, limit=2)
                       for i in items}
        mine = [r for r in rows if not r["bench"]]
        title = f"🏁 Cierre de semana — {fecha_corta(today)}"
        ai = self._ai_summary("viernes", rows, market_news, ticker_news)

        t = [title, ""]
        if mine:
            t.append("Tus acciones (cierre semana anterior → cierre de esta semana):")
            t.append(self._table_friday(mine))
            valid = [r for r in mine if r["change_pct"] is not None]
            if valid:
                best = max(valid, key=lambda r: r["change_pct"])
                worst = min(valid, key=lambda r: r["change_pct"])
                avg = sum(r["change_pct"] for r in valid) / len(valid)
                up = sum(1 for r in valid if r["change_pct"] > 0)
                t.append(f"Mejor: {best['symbol']} {_pct(best['change_pct'])} · "
                         f"Peor: {worst['symbol']} {_pct(worst['change_pct'])} · "
                         f"Promedio de tu lista: {_pct(avg)} ({up}/{len(valid)} al alza)")
            last_days = {r["last_day"] for r in mine}
            if last_days and max(last_days) < today and today.weekday() == 4:
                t.append("(El último dato es anterior a hoy: ¿feriado o cierre aún no publicado?)")
        else:
            t.append("Tu lista está vacía. Agrega acciones con: /agregar AAPL WALMEX.MX")
        bench = [r for r in rows if r["bench"]]
        if bench:
            t.append("Referencias: " + " · ".join(f"{r['name']} {_pct(r['change_pct'])}" for r in bench))
        pf_text, pf_html = self._pf("viernes", today)
        if pf_text:
            t += ["", pf_text]
        if ai:
            t += ["", "🧭 La semana en breve:", ai]
        if market_news:
            t += ["", "📰 Lo que movió al mercado:"]
            t += [self._news_line(n) for n in market_news]
        tn = [(s, ns) for s, ns in ticker_news.items() if ns]
        if tn:
            t += ["", "🗞 De tus acciones:"]
            for s, ns in tn:
                t += [f"{s}: {n.title} ({n.source})" for n in ns]
        if errors:
            t += ["", "Sin datos: " + ", ".join(e.split(":")[0] for e in errors)]
        text = "\n".join(t)

        report = Report("viernes", title, text=text, rows=rows, errors=errors, ok_count=len(mine))
        report.html = self._html_friday(title, rows, ai, market_news, ticker_news, errors, pf_html)
        report.path = self._save(report, today)
        return report

    @staticmethod
    def _table_friday(rows: list[dict]) -> str:
        head = f"{'Símbolo':<11}{'Cierre ant':>11}{'Cierre':>10}{'Var sem':>8}  {'Tendencia'}"
        lines = [head]
        for r in rows:
            lines.append(f"{r['symbol'][:10]:<11}{_p(r['prev_close']):>11}{_p(r['close']):>10}"
                         f"{_pct(r['change_pct']):>8}  {r['spark']}")
        return "```\n" + "\n".join(lines) + "\n```"

    def _pf(self, kind, today) -> tuple[str, str]:
        """Secciones extra: portafolio + agenda."""
        texts, htmls = [], []
        for fn in (self.portfolio_section, self.agenda_section):
            if not fn:
                continue
            try:
                t, h = fn(kind, today)
            except Exception as e:
                print(f"[WeeklyReport] sección: {e}")
                continue
            if t:
                texts.append(t)
                htmls.append(h)
        return "\n\n".join(texts), "".join(htmls)

    # ------------------------------------------------------------ IA
    def _ai_summary(self, kind, rows, market_news, ticker_news) -> str:
        if not self._brain or not self._brain.is_ready():
            return ""
        data = []
        for r in rows:
            if kind == "lunes":
                data.append(f"{r['symbol']} ({r['name']}): cierre viernes {_p(r['prev_close'])}, "
                            f"actual {_p(r['price'])} ({_pct(r['chg'])}), semana anterior {_pct(r['prev_week'])}")
            else:
                data.append(f"{r['symbol']} ({r['name']}): semana {_pct(r['change_pct'])}, "
                            f"máx {_p(r['high'])}, mín {_p(r['low'])}")
        heads = [f"- {n.title} ({n.source}; impacto {n.impact}) {n.why}" for n in market_news]
        for s, ns in ticker_news.items():
            heads += [f"- [{s}] {n.title} ({n.source})" for n in ns]
        if kind == "lunes":
            ask = ("Escribe 'Qué vigilar esta semana': 3 a 5 viñetas cortas (empieza cada una con '• '). "
                   "Usa SOLO los datos y titulares dados; no inventes fechas, cifras ni eventos.")
        else:
            ask = ("Resume cómo cerró la semana para estas acciones en 3 a 5 frases cortas, conectando "
                   "los movimientos con los titulares SOLO cuando el titular lo respalde. No inventes nada.")
        system = ("Eres un analista que escribe en español de México, claro y sobrio. Texto plano, "
                  "sin Markdown ni negritas. Nunca recomiendes comprar o vender.")
        user = ask + "\n\nDatos:\n" + "\n".join(data) + "\n\nTitulares:\n" + ("\n".join(heads) or "(ninguno)")
        try:
            from core.ai_brain import _clean_markdown
            return _clean_markdown(self._brain.complete(system, user, max_tokens=600))
        except Exception:
            return ""

    # ------------------------------------------------------------ formato
    @staticmethod
    def _news_line(n) -> str:
        stars = "●" * n.impact + "○" * (5 - n.impact)
        why = f" — {n.why}" if n.why else ""
        return f"{stars} {n.title} ({n.source}){why}"

    def _save(self, report: Report, d: date) -> str:
        path = settings.REPORTS_DIR / f"{d.isoformat()}_{report.kind}.html"
        try:
            path.write_text(report.html, encoding="utf-8")
            return str(path)
        except Exception as e:
            print(f"[WeeklyReport] no pude guardar {path}: {e}")
            return ""

    # ---- HTML (estilos en línea para que se vean bien en Gmail/Outlook)
    @staticmethod
    def _color(x):
        if x is None:
            return "#6b7280"
        return "#15803d" if x > 0 else ("#b91c1c" if x < 0 else "#374151")

    def _html_wrap(self, title: str, body: str) -> str:
        e = html.escape
        return (
            "<!DOCTYPE html><html lang='es'><head><meta charset='utf-8'>"
            f"<title>{e(title)}</title></head>"
            "<body style='margin:0;background:#f3f4f6;font-family:Segoe UI,Arial,sans-serif;color:#111827'>"
            "<div style='max-width:760px;margin:0 auto;padding:24px'>"
            f"<h1 style='font-size:22px;margin:0 0 4px'>{e(title)}</h1>"
            f"<div style='color:#6b7280;font-size:12px;margin-bottom:18px'>Generado por "
            f"{e(settings.ASSISTANT_NAME)} · {datetime.now():%d/%m/%Y %H:%M} · Datos de Yahoo Finance, "
            "pueden tener retraso. No es asesoría financiera.</div>"
            f"{body}</div></body></html>"
        )

    def _html_table(self, headers: list[str], rows: list[list[tuple[str, str]]]) -> str:
        th = "".join(f"<th style='text-align:{'left' if i == 0 else 'right'};padding:8px 10px;"
                     f"font-size:12px;color:#6b7280;border-bottom:1px solid #e5e7eb'>{html.escape(h)}</th>"
                     for i, h in enumerate(headers))
        trs = []
        for r in rows:
            tds = "".join(
                f"<td style='text-align:{'left' if i == 0 else 'right'};padding:8px 10px;"
                f"border-bottom:1px solid #f3f4f6;{style}'>{val}</td>"
                for i, (val, style) in enumerate(r))
            trs.append(f"<tr>{tds}</tr>")
        return ("<table style='width:100%;border-collapse:collapse;background:#fff;border-radius:10px;"
                f"overflow:hidden;font-size:14px'><tr>{th}</tr>{''.join(trs)}</table>")

    def _html_news(self, title, market_news, ticker_news) -> str:
        e = html.escape
        parts = []
        if market_news:
            lis = []
            for n in market_news:
                link = f"<a href='{e(n.link)}' style='color:#1d4ed8;text-decoration:none'>{e(n.title)}</a>" \
                    if n.link else e(n.title)
                why = f"<div style='color:#6b7280;font-size:12px'>{e(n.why)}</div>" if n.why else ""
                lis.append(f"<li style='margin-bottom:8px'><b>{'●' * n.impact}</b> {link} "
                           f"<span style='color:#6b7280'>({e(n.source)})</span>{why}</li>")
            parts.append(f"<h2 style='font-size:16px;margin:22px 0 8px'>{e(title)}</h2>"
                         f"<ul style='padding-left:18px;margin:0'>{''.join(lis)}</ul>")
        tn = [(s, ns) for s, ns in ticker_news.items() if ns]
        if tn:
            lis = []
            for s, ns in tn:
                for n in ns:
                    link = f"<a href='{e(n.link)}' style='color:#1d4ed8;text-decoration:none'>{e(n.title)}</a>" \
                        if n.link else e(n.title)
                    lis.append(f"<li style='margin-bottom:6px'><b>{e(s)}</b>: {link} "
                               f"<span style='color:#6b7280'>({e(n.source)})</span></li>")
            parts.append("<h2 style='font-size:16px;margin:22px 0 8px'>🗞 De tus acciones</h2>"
                         f"<ul style='padding-left:18px;margin:0'>{''.join(lis)}</ul>")
        return "".join(parts)

    def _html_ai(self, title, ai) -> str:
        if not ai:
            return ""
        body = "<br>".join(html.escape(line) for line in ai.splitlines() if line.strip())
        return (f"<h2 style='font-size:16px;margin:22px 0 8px'>{html.escape(title)}</h2>"
                f"<div style='background:#fff;border-radius:10px;padding:12px 14px;line-height:1.5'>{body}</div>")

    def _html_monday(self, title, rows, ai, market_news, ticker_news, errors, market_open,
                     pf_html: str = "") -> str:
        e = html.escape
        trs = []
        for r in rows:
            name = f"<b>{e(r['symbol'])}</b><div style='font-size:11px;color:#6b7280'>{e(r['name'] or '')}</div>"
            trs.append([(name, "background:#f9fafb" if r["bench"] else ""),
                        (_p(r["prev_close"]), ""), (_p(r["open"]), ""), (_p(r["price"]), ""),
                        (_pct(r["chg"]), f"color:{self._color(r['chg'])};font-weight:600"),
                        (_pct(r["prev_week"]), f"color:{self._color(r['prev_week'])}")])
        note = "" if market_open else ("<p style='color:#92400e'>Hoy aún no hay operaciones registradas "
                                       "(¿feriado o mercado sin abrir?).</p>")
        body = note + self._html_table(["Símbolo", "Cierre sem. ant.", "Apertura", "Actual",
                                        "Var", "Semana ant."], trs)
        body += pf_html
        body += self._html_ai("🔎 Qué vigilar esta semana", ai)
        body += self._html_news("📰 Noticias que pueden mover el mercado", market_news, ticker_news)
        if errors:
            body += f"<p style='color:#6b7280;font-size:12px'>Sin datos: {e(', '.join(errors))}</p>"
        return self._html_wrap(title, body)

    def _html_friday(self, title, rows, ai, market_news, ticker_news, errors, pf_html: str = "") -> str:
        e = html.escape
        trs = []
        for r in rows:
            name = f"<b>{e(r['symbol'])}</b><div style='font-size:11px;color:#6b7280'>{e(r['name'] or '')}</div>"
            trs.append([(name, "background:#f9fafb" if r["bench"] else ""),
                        (_p(r["prev_close"]), ""), (_p(r["open"]), ""), (_p(r["close"]), ""),
                        (f"{_p(r['high'])} / {_p(r['low'])}", "color:#6b7280"),
                        (_pct(r["change_pct"]), f"color:{self._color(r['change_pct'])};font-weight:600"),
                        (e(r["spark"]), "font-family:Consolas,monospace;letter-spacing:1px")])
        body = self._html_table(["Símbolo", "Cierre ant.", "Apertura lun", "Cierre", "Máx / Mín",
                                 "Var semana", "Tendencia"], trs)
        body += pf_html
        body += self._html_ai("🧭 La semana en breve", ai)
        body += self._html_news("📰 Lo que movió al mercado", market_news, ticker_news)
        if errors:
            body += f"<p style='color:#6b7280;font-size:12px'>Sin datos: {e(', '.join(errors))}</p>"
        return self._html_wrap(title, body)
