"""
core/bot_core.py
----------------
El "cerebro de bolsa" del bot, sin interfaz. Lo usan:
  - main.py   (orbe de escritorio, si NO hay servidor)
  - server.py (servidor 24/7 con Telegram)

La interfaz (orbe o Telegram) se conecta a través de un "notifier" con:
    notify(text, kind="info", important=False, chat_text="", item_keys=None)
    message(text)
    report(report, auto)
"""

import html as _html
import json
import threading
import time
from collections import deque
from datetime import date, timedelta

from config import settings
from services.banxico import Banxico
from services.gfinance import GoogleFinanceSheet, SheetError, template_csv
from services.calendar_service import CalendarService, fdate, next_trading_day
from services.email_service import send_email
from services import db, ledger_query
from services.health import HealthMonitor, make_backup
from services.motherduck import MotherDuckError, MotherDuckSync
from services.history import History, performance
from services.market_data import MarketData, MarketDataError, monday_of
from services.market_mood import MoodService
from services.market_news import MarketNewsService, format_item
from services.news_digest import NewsDigest
from services.ledger import Ledger
from services.performance import PerformanceEngine, performance_text
from services.ai_usage import TRACKER as AI_USAGE
from services.portfolio import (FX, Portfolio, accounts_text, change_since, consolidate, money, portfolio_text,
                                valuate, weekly_text)
from services.price_alerts import (AlertParseError, PriceAlerts, describe, parse_alert, trigger_text,
                                   when_phrase)
from services.risk import analyze, distribution_text, risk_oneliner, risk_text
from services.risk_engine import RiskEngine, risk_report_text
from services.scheduler import DailyJobs
from services.statement_parser import parse_statement
from services.watchlist import Watchlist
from services.weekly_report import WeeklyReporter

HELP_SHORT = """Nova · cómo usarme
Lo más fácil: /menu (con botones) o escríbeme normal: "¿cómo va mi portafolio?", "avísame si FUNO baja de 35".

💼 Mi dinero — /portafolio · /rendimiento · /totales · /dividendos
📈 Mercado — /noticias (resumen del día) · /cotizar · /calendario
🧭 Riesgo — /riesgo · /frontera
🔔 Alertas — /alerta FUNO11 < 35 · /alertas
📄 Cargar datos — mándame tus estados de cuenta (PDF, captura o Excel)
⚙️ Ajustes — /saldo · /diagnostico · /silencio 60

Todos los comandos y opciones: /ayuda todo"""

HELP = """Todos los comandos (por grupo). Lo más fácil: /menu

💼 MI DINERO
/portafolio — todo consolidado (tarjeta) · /portafolio texto · /portafolio cuentas
/rendimiento — rendimiento real (TIR), vs S&P/IPC/CETES, dividendos, ventas e ISR · /rendimiento texto
/distribucion — por sector, renta fija y efectivo · /grafica 3m — vs S&P 500 e IPC (1m, 3m, 6m, 1a)
/dividendos — ingreso estimado · /rentafija — CETES, bonos… (o /rentafija CETES 50000 10.5% 2027-03-15)
/movimientos · /aportacion 5000 2026-03-01 · /retiro 500 · /borrarmovimiento
/totales dividendos FUNO 2026 · /totales ingresos 12m por=mes · /totales aportaciones por=año — sumas exactas
📄 Mándame tus estados de cuenta (PDF, captura o Excel) y los cargo.
/posicion VOO 2 480 USD · /quitarposicion AAPL · /quitarrentafija Nombre · /cuentas · /borrarcuenta Nombre

📈 MERCADO
/noticias — resumen del día con links (sale solo cada noche) · /noticias nuevo
/mercado — noticias en vivo · /cotizar [símbolos] · /animo — cómo va hoy
/calendario — resultados y dividendos próximos · /resumen lunes | viernes
/lista · /agregar AAPL WALMEX.MX · /quitar AAPL

🧭 RIESGO
/riesgo — score 0-100 (VaR, CVaR, beta, GARCH, inflación) · /riesgo detalle
/frontera — frontera eficiente de Markowitz

🔔 ALERTAS
/alerta NVDA < 150 (también > 200, -5%, "< 3500 MXN") · /alertas · /quitaralerta 3
/silencio 60 — avisos sin sonido · /avisos — reactivar

⚙️ AJUSTES
/saldo — consumo y saldo de Claude · /saldo 10 · /saldo aviso 3
/hojaprecios — precios de la BMV con Google Finance
/diagnostico · /estado · /respaldo · /olvidar (reinicia la conversación)
/sincronizar — copia tu base a MotherDuck ahora (se hace sola cada noche)

O escríbeme normal: "¿por qué cayó Banorte hoy?", "avísame si NVDA baja de 150"."""


class BotCore:
    def __init__(self, notifier):
        self.n = notifier
        self.brain = None
        self.watchlist = Watchlist()
        self.market = MarketData()
        self.gfinance = GoogleFinanceSheet()
        self.market.alt = self.gfinance          # precios de la BMV desde Google Finance
        self.market_news = MarketNewsService(self.watchlist, brain=None, on_alert=self._on_market_alert)
        self.reporter = WeeklyReporter(self.watchlist, self.market, self.market_news, brain=None,
                                       on_report=self._on_report, send_email=send_email)
        self.portfolio = Portfolio()
        self.digest = NewsDigest(self.market_news, self.watchlist, self.portfolio, brain=None)
        AI_USAGE.on_warn = lambda text: self.n.notify(text, kind="info", important=True)
        self.fx = FX(self.market)
        self.reporter.portfolio_section = self._portfolio_section
        self.mood = MoodService(self.watchlist, self.market, portfolio=self.portfolio, fx=self.fx)
        self.alerts = PriceAlerts(self.market, self.fx, on_trigger=self._on_price_alert)
        self.calendar = CalendarService(self.portfolio, self.watchlist, self.fx)
        self.history = History()
        self.banxico = Banxico()
        self.ledger = Ledger()
        self.performance = PerformanceEngine(self.ledger, self.portfolio, self.market, self.fx, self.banxico)
        self.risk_engine = RiskEngine(self.portfolio, self.market, self.fx, self.banxico)
        self._risk_lock = threading.Lock()
        self._risk_cache_path = settings.DATA_DIR / "risk_cache.json"
        self.reporter.agenda_section = self._agenda_section
        self.health = HealthMonitor(self, notify=lambda t: self.n.notify(t, kind="info"))
        self.jobs = DailyJobs()
        self.jobs.add("snapshot", settings.SNAPSHOT_TIME, self._job_snapshot, weekdays=range(5))
        self.jobs.add("earnings", settings.EARNINGS_REMINDER_TIME, self._job_earnings, weekdays=range(7))
        self.jobs.add("risk", settings.RISK_TIME, self._job_risk, weekdays=range(5))
        if settings.NEWS_DIGEST_ENABLED and settings.MARKET_ENABLED:
            self.jobs.add("news_digest", settings.NEWS_DIGEST_TIME, self._job_digest, weekdays=range(7))
        if settings.WEEKLY_BACKUP:
            self.jobs.add("backup", (20, 0), self._job_backup, weekdays=[6])
        self.mdsync = MotherDuckSync()
        if settings.MOTHERDUCK_ENABLED:
            self.jobs.add("motherduck", settings.MOTHERDUCK_SYNC_TIME, self._job_motherduck, weekdays=range(7))
        self.events: deque = deque(maxlen=300)    # para la API: (id, ts, kind, bubble, chat)
        self._event_id = 0
        self._ev_lock = threading.Lock()

    # ------------------------------------------------------------ ciclo
    def attach_brain(self, brain):
        self.brain = brain
        self.market_news._brain = brain
        self.digest.brain = brain
        self.reporter._brain = brain

    def start(self):
        self.market_news.start()
        self.reporter.start()
        self.mood.start()
        self.alerts.start()
        if settings.MARKET_ENABLED:
            self.jobs.start()
            self.health.start()

    def stop(self):
        for svc in (self.market_news, self.reporter, self.mood, self.alerts, self.jobs, self.health):
            try:
                svc.stop()
            except Exception:
                pass

    def mood_state(self) -> dict:
        return self.mood.state()

    # ------------------------------------------------------------ eventos (para la API)
    def _push_event(self, kind: str, bubble: str, chat: str):
        with self._ev_lock:
            self._event_id += 1
            self.events.append({"id": self._event_id, "ts": time.time(), "kind": kind,
                                "bubble": bubble, "chat": chat})

    def events_since(self, last_id: int) -> list[dict]:
        with self._ev_lock:
            return [e for e in self.events if e["id"] > last_id]

    # ------------------------------------------------------------ herramientas de la IA
    def tools(self) -> dict:
        """Herramientas de bolsa para AIBrain (mismas en escritorio, servidor y cliente)."""
        def join(symbols):
            if isinstance(symbols, str):
                return symbols
            return " ".join(symbols or [])
        return {
            "get_market_news": lambda hours=24: self.command("/mercado", origin="api"),
            "get_news_digest": lambda: self.command("/noticias", origin="api"),
            "get_performance": lambda: self.command("/rendimiento", origin="api"),
            "get_stock_quotes": lambda symbols=None: self.command(f"/cotizar {join(symbols)}".strip(), origin="api"),
            "watchlist_show": lambda: self.command("/lista", origin="api"),
            "watchlist_add": lambda symbols: self.command(f"/agregar {join(symbols)}", origin="api"),
            "watchlist_remove": lambda symbols: self.command(f"/quitar {join(symbols)}", origin="api"),
            "weekly_report": lambda kind="lunes": self._tool_report(kind),
            "get_portfolio": lambda: self.command("/portafolio", origin="api"),
            "get_calendar": lambda: self.command("/calendario", origin="api"),
            "get_dividends": lambda: self.command("/dividendos", origin="api"),
            "query_movements": lambda **kw: self.command(ledger_query.tool_command(**kw), origin="api"),
            "get_risk": lambda: self.command("/riesgo detalle", origin="api"),
            "send_risk_chart": lambda: self.command("/riesgo", origin="tool"),
            "send_frontier_chart": lambda: self.command("/frontera", origin="tool"),
            "send_portfolio_chart": lambda days=90: self.command(f"/grafica {days}", origin="tool"),
            "send_distribution_chart": lambda: self.command("/distribucion", origin="tool"),
            "set_price_alert": lambda symbol, condition: self.command(f"/alerta {symbol} {condition}", origin="api"),
            "list_price_alerts": lambda: self.command("/alertas", origin="api"),
            "remove_price_alert": lambda target: self.command(f"/quitaralerta {target}", origin="api"),
        }

    def _tool_report(self, kind: str) -> str:
        kind = "viernes" if str(kind).lower().startswith("vie") else "lunes"
        self.command(f"/resumen {kind}")
        return (f"El resumen del {kind} ya se le mostró completo al usuario. "
                "Responde solo con una frase breve; no repitas la tabla.")

    # ------------------------------------------------------------ comandos
    def command(self, text: str, origin: str = "local") -> str | None:
        """Ejecuta un comando de bolsa. Devuelve None si no es de este núcleo
        (para que la interfaz lo maneje: /silencio, /olvidar...)."""
        parts = text.strip()[1:].split()
        cmd = (parts[0].lower().split("@")[0] if parts else "ayuda")
        args = parts[1:]
        if cmd in ("ayuda", "help", "start", "?", "menu", "menú"):
            full = any(a.lower() in ("todo", "todos", "completa", "all") for a in args)
            return HELP if full else HELP_SHORT
        if cmd in ("lista", "watchlist"):
            return self.watchlist_text()
        if cmd in ("agregar", "añadir", "add"):
            return self.watchlist_add(args) if args else "Uso: /agregar AAPL WALMEX.MX"
        if cmd in ("quitar", "borrar", "remove"):
            return self.watchlist_remove(args) if args else "Uso: /quitar AAPL"
        if cmd in ("cotizar", "precios", "quotes"):
            return self.quotes_text(args or None)
        if cmd in ("animo", "ánimo"):
            if self.mood.state()["avg"] is None:
                self.mood.refresh()
            return self.mood.describe()
        if cmd in ("rendimiento", "rendimientos", "desempeno", "desempeño", "tir"):
            return self._cmd_performance(args, origin)
        if cmd in ("aportacion", "aportación", "deposito", "depósito", "retiro"):
            return self._cmd_flow(cmd, args)
        if cmd in ("movimientos", "bitacora", "bitácora"):
            return self._cmd_movements(args)
        if cmd in ("totales", "total", "cuanto", "cuánto", "suma"):
            return self._cmd_totals(args)
        if cmd == "borrarmovimiento":
            m = self.ledger.remove_manual(int(args[0]) if args and args[0].isdigit() else 1)
            return (f"✓ Borré: {m['type']} de ${m['amount']:,.2f} del {m['date']} ({m['account']})." if m
                    else "No hay movimientos anotados a mano para borrar.")
        if cmd in ("saldo", "consumo", "tokens", "creditos", "créditos"):
            return self._cmd_balance(args)
        if cmd in ("noticias", "resumendia", "digest"):
            return self._cmd_digest(args, origin)
        if cmd == "mercado":
            if not self.market_news.recent(hours=24, min_impact=3, limit=1):
                self.market_news.scan(alert=False)
            return "📰 Noticias que pueden mover la bolsa (24 h):\n" + self.market_news.describe_recent(24)
        if cmd == "resumen":
            kind = "viernes" if args and args[0].lower().startswith(("vie", "fri", "cie")) else "lunes"
            if origin == "api":
                return self.reporter.build(kind).text
            self.reporter.run_now(kind, email="correo" in [a.lower() for a in args])
            return ""
        if cmd in ("diagnostico", "diagnóstico", "diag"):
            return self.diagnostics()
        if cmd in ("alerta", "alert"):
            if not args:
                return ("Uso:\n/alerta NVDA < 150   (baja a 150)\n/alerta NVDA > 200   (sube a 200)\n"
                        "/alerta NVDA 150     (adivino si es al bajar o al subir)\n"
                        "/alerta AAPL < 3500 MXN   (en pesos)\n/alerta NVDA -5%   (cae 5% en el día)")
            try:
                alert, q = self.alerts.add(parse_alert(args))
            except AlertParseError as e:
                return f"No entendí la alerta: {e}. Escribe /alerta para ver ejemplos."
            except MarketDataError as e:
                return f"No pude consultar el precio: {e}"
            now = f"{q['price']:,.2f} {q['currency']}"
            return (f"✅ Listo. Te aviso cuando {alert['symbol']} {when_phrase(alert)}.\n"
                    f"Ahora está en {now}.")
        if cmd == "alertas":
            act = self.alerts.active()
            if not act:
                return "No tienes alertas de precio. Crea una: /alerta NVDA < 150"
            return ("🔔 Tus alertas:\n" + "\n".join(describe(a) for a in act) +
                    f"\n\nQuitar una: /quitaralerta {act[0]['id']}")
        if cmd == "quitaralerta":
            if not args:
                return "Uso: /quitaralerta 3   o   /quitaralerta NVDA"
            if args[0].lstrip("#").isdigit():
                return "✓ Alerta quitada." if self.alerts.remove(int(args[0].lstrip("#"))) \
                    else "No encontré esa alerta. Revisa /alertas."
            n = self.alerts.remove_symbol(args[0])
            return f"✓ Quité {n} alerta(s) de {args[0].upper()}." if n else f"No tenías alertas de {args[0].upper()}."
        if cmd in ("calendario", "agenda"):
            return self.calendar.calendar_text()
        if cmd in ("dividendos", "dividends"):
            return self.calendar.dividends_text()
        if cmd == "riesgo":
            return self._cmd_risk(args, origin)
        if cmd in ("hojaprecios", "googlefinance", "hoja"):
            return self._cmd_gsheet(args, origin)
        if cmd in ("frontera", "markowitz", "eficiente"):
            return self._cmd_frontier(args, origin)
        if cmd in ("distribucion", "distribución", "sectores", "pastel"):
            return self._cmd_distribution(origin)
        if cmd in ("grafica", "gráfica", "chart"):
            return self._cmd_chart(args, origin)
        if cmd == "estado":
            return self.health.status_text()
        if cmd in ("sincronizar", "motherduck", "sync"):
            return self._cmd_sync()
        if cmd == "respaldo":
            path = make_backup()
            self.n.document(path, "🗄 Respaldo de tus datos de Nova")
            return "" if origin == "local" else f"Respaldo creado: {path}"
        if cmd in ("portafolio", "portfolio", "cartera", "posiciones"):
            return self._cmd_portfolio(args, origin)
        if cmd in ("rentafija", "renta"):
            return self._cmd_fixed(args)
        if cmd in ("quitarrentafija", "quitarrenta"):
            if not args:
                return "Uso: /quitarrentafija Nombre   (ve los nombres con /rentafija)"
            n = self.portfolio.remove_fixed(" ".join(args))
            return f"✓ Quité {n} inversión(es) de renta fija." if n else "No encontré esa inversión. Revisa /rentafija."
        if cmd in ("posicion", "posición"):
            return self._cmd_position(args)
        if cmd in ("quitarposicion", "quitarposición"):
            if not args:
                return "Uso: /quitarposicion AAPL"
            n = self.portfolio.remove(args[0])
            return f"✓ Quité {args[0].upper()} ({n} posición{'es' if n != 1 else ''})." if n \
                else f"No tenía {args[0].upper()} en tu portafolio."
        if cmd == "cuentas":
            accts = self.portfolio.accounts()
            if not accts:
                return "Aún no tienes cuentas cargadas."
            return "Tus cuentas:\n" + "\n".join(
                f"• {k} — {v.get('currency', 'MXN')}" + (f", corte {v['as_of']}" if v.get("as_of") else "")
                for k, v in accts.items())
        if cmd == "borrarcuenta":
            name = " ".join(args)
            if not name:
                return "Uso: /borrarcuenta Nombre de la cuenta (ve los nombres con /cuentas)"
            if self.portfolio.remove_account(name):
                self.ledger.remove_account(name)
                return f"✓ Borré la cuenta {name} (posiciones y movimientos)."
            if name in self.ledger.accounts():
                self.ledger.remove_account(name)
                return f"✓ Borré los movimientos de la cuenta {name}."
            return f"No encontré la cuenta «{name}». Revisa con /cuentas."
        return None

    def _cmd_chart(self, args, origin) -> str:
        from services import charts
        if not self.portfolio.has_positions():
            return "Para la gráfica de rendimiento necesito acciones o ETFs en tu portafolio."
        aliases = {"1m": 30, "3m": 90, "6m": 180, "1a": 365, "1y": 365, "año": 365}
        days = 90
        if args:
            a0 = args[0].lower()
            days = aliases.get(a0, int(a0) if a0.isdigit() else 90)
        days = max(14, min(730, days))
        out = settings.REPORTS_DIR / f"grafica_{days}d.png"
        try:
            perf = performance(self.portfolio, self.market, days)
            val = valuate(self.portfolio, self.market, self.fx)
            try:
                usd_q = self.market.quote("MXN=X")
                usd_rate, usd_chg = usd_q["price"], usd_q["change_pct"]
            except MarketDataError:
                usd_rate, usd_chg = val["total"].get("usd_rate"), None
            charts.performance_card(perf, val["total"]["mxn"], val["total"]["day_mxn"], val["total"]["day_pct"],
                                    usd_rate, usd_chg, days, out, has_fixed=bool(val["total"]["fixed_mxn"]))
        except Exception as e:
            return f"No pude hacer la gráfica: {e}"
        parts = [f"Tus acciones: {perf['portfolio'][-1]:+.1f}%"]
        for label, vals in perf["bench"].items():
            if vals and vals[-1] is not None:
                parts.append(f"{label}: {vals[-1]:+.1f}%")
        summary = f"📈 Últimos {days} días (en pesos) · " + " · ".join(parts)
        self.n.photo(str(out), summary)
        if origin == "local":
            return ""
        return summary + "\n(La gráfica ya se le envió al usuario.)"

    def _cmd_distribution(self, origin) -> str:
        from services import charts
        if not self.portfolio.has_any():
            return "Primero carga tu portafolio (mándame tus estados de cuenta)."
        val = valuate(self.portfolio, self.market, self.fx)
        r = analyze(val, self.fx, self.calendar)
        text = distribution_text(r)
        if not r.get("total"):
            return text
        out = settings.REPORTS_DIR / "distribucion.png"
        try:
            charts.distribution_card(r, out)
        except Exception as e:
            return text + f"\n(No pude dibujar la gráfica: {e})"
        self.n.photo(str(out), text.split("\n")[0] + "\n" + text.split("\n")[1])
        if origin == "local":
            return ""
        return text + "\n(La gráfica ya se le envió al usuario.)"

    # ------------------------------------------------------------ rendimiento real
    def _cmd_performance(self, args, origin) -> str:
        words = [a.lower() for a in args]
        try:
            r = self.performance.compute()
        except Exception as e:
            return f"No pude calcular tu rendimiento: {e}"
        text = performance_text(r)
        if r.get("empty") or origin == "api" and "enviar" not in words or any(w.startswith("text") for w in words):
            return text
        from services import charts
        try:
            out = charts.performance_real_card(r, settings.REPORTS_DIR / "rendimiento.png")
        except Exception as e:
            return text + f"\n(No pude dibujar la tarjeta: {e})"
        ann = r["days"] >= 90
        main = r["irr"] if ann else r["period_return"]
        caption = (f"📊 {'TIR' if ann else 'Rendimiento'} {main * 100:+.1f}%{' anual' if ann else ''} · "
                   f"ganancia {'+' if r['profit'] >= 0 else '-'}${abs(r['profit']):,.0f} desde el "
                   f"{r['start'].day}/{r['start'].month:02d}/{r['start'].year}" if main is not None else "📊 Rendimiento real")
        caption += "\nDetalle: /rendimiento texto · Movimientos: /movimientos"
        self.n.photo(str(out), caption)
        if origin == "local":
            return ""
        return "" if origin not in ("tool", "api") else text + "\n(La tarjeta ya se le envió al usuario.)"

    def _match_account(self, words: list[str]) -> str | None:
        names = list(dict.fromkeys(list(self.portfolio.accounts()) + self.ledger.accounts()))
        if not words:
            return names[0] if len(names) == 1 else None
        q = " ".join(words).lower()
        exact = [n for n in names if n.lower() == q]
        if exact:
            return exact[0]
        hits = [n for n in names if q in n.lower()]
        return hits[0] if len(hits) == 1 else None

    def _cmd_flow(self, cmd: str, args) -> str:
        """/aportacion 5000 [2026-03-01] [cuenta] · /retiro 500 [fecha] [cuenta]"""
        kind = "withdrawal" if cmd == "retiro" else "deposit"
        usage = (f"Uso: /{'retiro' if kind == 'withdrawal' else 'aportacion'} 5000 [AAAA-MM-DD] [cuenta]\n"
                 "Ejemplo: /aportacion 5000 2026-03-01 GBM 0403 (sin fecha = hoy).")
        if not args:
            return usage
        try:
            amount = float(args[0].replace("$", "").replace(",", ""))
        except ValueError:
            return usage
        rest = args[1:]
        day = date.today()
        if rest:
            try:
                day = date.fromisoformat(rest[0])
                rest = rest[1:]
            except ValueError:
                pass
        if amount <= 0 or day > date.today():
            return usage
        acct = self._match_account(rest)
        if not acct:
            names = ", ".join(dict.fromkeys(list(self.portfolio.accounts()) + self.ledger.accounts())) or "(ninguna)"
            return f"¿A qué cuenta? Escríbela al final. Tus cuentas: {names}"
        cur = self.portfolio.account_currency(acct) if acct in self.portfolio.accounts() else "MXN"
        self.ledger.add_manual(acct, kind, amount, day, cur)
        what = "Retiro" if kind == "withdrawal" else "Aportación"
        return (f"✓ {what} de ${amount:,.2f} {cur} el {day.isoformat()} en {acct}. "
                "Ver /rendimiento · Deshacer: /borrarmovimiento")

    def _cmd_totals(self, args) -> str:
        if not args:
            return ledger_query.USAGE
        try:
            q = ledger_query.parse(" ".join(args), self.ledger.accounts())
        except ledger_query.QueryError as e:
            return str(e)
        return ledger_query.totals_text(self.ledger, q)

    def _cmd_movements(self, args) -> str:
        from services.statement_parser import MOV_LABEL
        n = int(args[0]) if args and args[0].isdigit() else 15
        movs = self.ledger.movements(limit=n)
        if not movs:
            return ("Aún no tengo movimientos. Mándame tus estados de cuenta o anótalos: "
                    "/aportacion 5000 2026-03-01 · /retiro 500")
        lines = []
        for m in reversed(movs):
            sym = (m.get("symbol") or "").replace(".MX", "")
            short = {"capital_return": "reemb. capital", "distribution": "distrib. FIBRA"}
            lines.append(f"{m['date'][5:]} {short.get(m['type'], MOV_LABEL.get(m['type'], m['type']))[:14]:<14} {sym[:9]:<9}"
                         f"{m['amount']:>10,.2f}{' ✍' if m.get('source') == 'manual' else ''}")
        return (f"🧾 Últimos {len(movs)} movimientos (✍ = anotado a mano)\n```\n" + "\n".join(lines) + "\n```"
                + "\nMás: /movimientos 40 · Borrar el último a mano: /borrarmovimiento")

    # ------------------------------------------------------------ saldo de Claude
    def _cmd_balance(self, args) -> str:
        """/saldo · /saldo 10 (USD que tienes) · /saldo aviso 3"""
        def num(x):
            try:
                return float(str(x).replace("$", "").replace(",", ""))
            except ValueError:
                return None
        words = [a.lower() for a in args]
        if words and words[0] in ("aviso", "alerta", "avisar") and len(args) > 1 and num(args[1]) is not None:
            AI_USAGE.set_warn(num(args[1]))
            return f"✓ Te aviso cuando el saldo estimado de Claude baje de ${num(args[1]):,.2f} USD."
        if args and num(args[0]) is not None:
            v = num(args[0])
            if v < 0 or v > 100000:
                return "Ese saldo no se ve bien. Ejemplo: /saldo 10 (en dólares, como aparece en la Console)."
            AI_USAGE.set_balance(v)
            return (f"✓ Anotado: ${v:,.2f} USD de saldo en Claude. A partir de ahora descuento lo que gaste "
                    f"Nova y te aviso cuando queden menos de ${AI_USAGE._d.get('warn_usd', 2):,.2f}.\n\n"
                    + AI_USAGE.report())
        return AI_USAGE.report()

    # ------------------------------------------------------------ resumen nocturno de noticias
    def make_digest(self) -> dict:
        d = self.digest.build()
        self.digest.save(d)
        return d

    def _job_digest(self):
        d = self.make_digest()
        self.n.notify(d["text"], kind="digest")

    def _cmd_digest(self, args, origin) -> str:
        """/noticias: el resumen de hoy (si ya salió) o uno nuevo. /noticias nuevo lo rehace."""
        words = [a.lower() for a in args]
        last = self.digest.last()
        fresh = any(w in ("nuevo", "ya", "ahora", "actualizar") for w in words)
        if last and last.get("date") == date.today().isoformat() and not fresh:
            return last["text"] + "\n\n(Para rehacerlo con lo más reciente: /noticias nuevo)"
        if origin != "api":
            self.n.message("🗞 Armando el resumen de noticias, dame unos segundos…")
        return self.make_digest()["text"]

    # ------------------------------------------------------------ /portafolio
    def _cmd_portfolio(self, args, origin) -> str:
        """/portafolio (tarjeta consolidada) · /portafolio texto · /portafolio cuentas"""
        words = [a.lower() for a in args]
        val = valuate(self.portfolio, self.market, self.fx)
        if any(w.startswith(("cuenta", "estado", "separado")) for w in words):
            return accounts_text(val, self.portfolio)
        text = portfolio_text(val, self.portfolio, self.fx)
        want_card = not any(w.startswith(("texto", "tabla", "text")) for w in words)
        if origin == "api" and "enviar" not in words or not val["accounts"] or not want_card:
            return text
        from services import charts
        c = consolidate(val, self.fx)
        try:
            out = charts.portfolio_card(c, settings.REPORTS_DIR / "portafolio.png")
        except Exception as e:
            return text + f"\n(No pude dibujar la tarjeta: {e})"
        day = (f" · Hoy {'+' if c['day'] >= 0 else '-'}{money(abs(c['day']))} ({c['day_pct']:+.2f}%)"
               if c["day"] and c["day_pct"] is not None else "")
        caption = (f"💼 {money(c['total'])} MXN{day}\n"
                   "En texto: /portafolio texto · Por cuenta: /portafolio cuentas")
        if c["errors"]:
            caption += "\nSin datos: " + ", ".join(e.split(":")[0] for e in c["errors"])
        self.n.photo(str(out), caption)
        if origin == "local":
            return ""
        return "" if origin != "tool" and origin != "api" else text + "\n(La tarjeta ya se le envió al usuario.)"

    # ------------------------------------------------------------ Google Finance (BMV)
    def _mx_symbols(self) -> list[str]:
        syms = [p["symbol"] for p in self.portfolio.positions()] + self.watchlist.symbols()
        return list(dict.fromkeys(s.upper() for s in syms if s.upper().endswith(".MX")))

    def _send_template(self, symbols: list[str]) -> str:
        path = settings.REPORTS_DIR / "precios_nova.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(template_csv(symbols), encoding="utf-8")
        self.n.document(str(path), "🟢 Plantilla de precios para Google Sheets")
        return str(path)

    def _cmd_gsheet(self, args, origin) -> str:
        """/hojaprecios · /hojaprecios LINK · /hojaprecios plantilla · /hojaprecios quitar"""
        steps = ("Cómo activarla (5 min, una sola vez):\n"
                 "1. Abre sheets.new en tu compu. En Archivo → Configuración, pon Configuración regional: México.\n"
                 "2. Archivo → Importar → Subir → el archivo precios_nova.csv que te mandé → "
                 "«Reemplazar hoja actual» (deja marcado convertir texto a números y fórmulas).\n"
                 "3. Revisa que price, closeyest y changepct tengan números. #N/A = corrige el símbolo en la "
                 "columna google (ej. BMV:FUNO11). #ERROR! = Ctrl+H, busca , y reemplaza por ; con "
                 "«Buscar también en fórmulas».\n"
                 "4. Archivo → Compartir → Publicar en la web → elige la hoja y «Valores separados por "
                 "comas (.csv)» → Publicar → copia el link.\n"
                 "5. Mándame: /hojaprecios EL_LINK")
        a0 = args[0].lower() if args else ""
        if a0 in ("quitar", "apagar", "off"):
            self.gfinance.disable()
            return "✓ Listo, vuelvo a usar solo Yahoo para los precios."
        if a0.startswith("http"):
            try:
                rows = self.gfinance.set_url(args[0])
            except SheetError as e:
                return f"✗ {e}"
            ok = [s for s, r in rows.items() if r["price"]]
            bad = [f"{s} ({r['error']})" for s, r in rows.items() if not r["price"]]
            missing = [s for s in self._mx_symbols() if s not in rows]
            t = [f"✅ Hoja conectada: {len(ok)} precio(s) de Google Finance."]
            if bad:
                t.append("Sin precio (revisa la columna google): " + ", ".join(bad))
            if missing:
                t.append("Faltan en la hoja: " + ", ".join(missing) + ". Escribe /hojaprecios plantilla y "
                         "vuelve a importarla.")
            return "\n".join(t) + "\n\nCompara con Yahoo: /hojaprecios"
        symbols = self._mx_symbols() or ["NAFTRAC.MX"]
        if a0 in ("plantilla", "csv", "template") or not self.gfinance.available:
            self._send_template(symbols)
            head = ("🟢 Te mandé precios_nova.csv con " + str(len(symbols)) + " emisora(s) de la BMV: "
                    + ", ".join(s.replace(".MX", "") for s in symbols) + ".")
            if self.gfinance.available:
                return head + ("\nImpórtala en la misma hoja (Archivo → Importar → Reemplazar hoja actual); "
                               "el link publicado no cambia.")
            return head + "\n\n" + steps
        # comparación Yahoo vs Google
        rows = self.gfinance.rows()
        if not rows:
            return f"✗ No pude leer tu hoja: {self.gfinance.last_error or 'sin datos'}.\n\n{steps}"
        lines = [f"{'Emisora':<10}{'Google':>9}{'Yahoo':>9}{'Dif':>7}"]
        notes = []
        for s in symbols:
            g = rows.get(s)
            try:
                y = self.market._yahoo_quote(s)["price"]
            except MarketDataError:
                y = None
            gp = g["price"] if g else None
            diff = f"{(y / gp - 1) * 100:+.1f}%" if gp and y else "—"
            lines.append(f"{s.replace('.MX', '')[:9]:<10}{(f'{gp:,.2f}' if gp else '—'):>9}"
                         f"{(f'{y:,.2f}' if y else '—'):>9}{diff:>7}")
            if not g:
                notes.append(f"{s} no está en la hoja")
            elif not gp:
                notes.append(f"{s}: {g['error']}")
        t = "🟢 Precios BMV: Google Finance vs Yahoo\n```\n" + "\n".join(lines) + "\n```\n" \
            "Para las acciones .MX uso el precio de Google; Yahoo queda para EE.UU. y el historial."
        if notes:
            t += "\n⚠ " + "; ".join(notes) + ". Actualiza con /hojaprecios plantilla."
        return t

    # ------------------------------------------------------------ riesgo cuantitativo (v8)
    def _risk_key(self) -> str:
        """Huella del portafolio: si cambia, el cálculo del día se rehace."""
        pos = sorted((p["symbol"], round(p["qty"], 6)) for p in self.portfolio.positions())
        fixed = sorted((f.get("name", ""), round(float(f.get("amount") or 0), 2), f.get("rate"))
                       for f in self.portfolio.fixed_income())
        cash = sorted((k, v.get("cash")) for k, v in self.portfolio.accounts().items())
        return json.dumps([pos, fixed, cash, settings.RISK_LOOKBACK_YEARS], default=str)

    def _risk_cache(self) -> dict:
        try:
            return json.loads(self._risk_cache_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def risk_result(self, force: bool = False) -> dict:
        """Resultado del motor de riesgo; se reutiliza el del día si el portafolio no cambió."""
        with self._risk_lock:
            cache = self._risk_cache()
            key = self._risk_key()
            last = cache.get("last")
            if (not force and last and cache.get("key") == key and last.get("date") == date.today().isoformat()):
                return last
            r = self.risk_engine.compute()
            scores = cache.get("scores", {})
            scores[r["date"]] = round(r["score"]["score"], 1)
            scores = dict(sorted(scores.items())[-120:])
            try:
                self._risk_cache_path.write_text(
                    json.dumps({"key": key, "last": r, "prev": last, "scores": scores}, default=str),
                    encoding="utf-8")
            except Exception:
                pass
            return json.loads(json.dumps(r, default=str))

    def _cmd_risk(self, args, origin) -> str:
        from services import charts
        if not self.portfolio.has_any():
            return "Primero carga tu portafolio (mándame tus estados de cuenta)."
        words = [a.lower() for a in args]
        detail = any(w.startswith(("detalle", "completo", "todo")) for w in words) or origin == "api"
        force = any(w in ("ya", "nuevo", "recalcular", "actualizar") for w in words)
        send = origin != "api" or "enviar" in words          # el cliente remoto pide la tarjeta con "enviar"
        val = valuate(self.portfolio, self.market, self.fx)
        basic = risk_text(analyze(val, self.fx, self.calendar))
        try:
            r = self.risk_result(force)
        except Exception as e:
            return basic + f"\n\n(No pude calcular el score de riesgo: {e})"
        sc = r["score"]
        caption = (f"🧭 Score de riesgo: {sc['score']:.0f}/100 — {sc['label']}\n"
                   "Detalle: /riesgo detalle · ¿Se puede menos riesgo? /frontera")
        if send:
            try:
                out = charts.risk_card(r, settings.REPORTS_DIR / "riesgo.png")
                self.n.photo(str(out), caption)
            except Exception as e:
                caption += f"\n(No pude dibujar la tarjeta: {e})"
                detail = True
        if detail:
            text = risk_report_text(r) + "\n\n" + basic
            return text + ("\n(La tarjeta ya se le envió al usuario.)" if send and origin != "local" else "")
        if origin == "local":
            return ""
        return caption + "\n(La tarjeta ya se le envió al usuario.)"

    def _cmd_frontier(self, args, origin) -> str:
        from services import charts
        if not self.portfolio.has_positions():
            return "Para la frontera eficiente necesito acciones o ETFs en tu portafolio."
        try:
            r = self.risk_result()
        except Exception as e:
            return f"No pude calcular la frontera: {e}"
        mk = r.get("markowitz")
        if not mk:
            return "La frontera eficiente necesita al menos 2 acciones/ETFs con historial."
        cur_v, cur_r = mk["current"]
        top = sorted(zip(mk["symbols"], mk["w_maxsharpe"]), key=lambda x: -x[1])
        text = (f"🎯 Frontera eficiente (solo acciones): tu volatilidad {cur_v * 100:.1f}% con rendimiento esperado "
                f"{cur_r * 100:.1f}%. Sharpe tuyo {mk['sharpe_current']:.2f} vs máximo {mk['sharpe_max']:.2f}.\n"
                "Máximo Sharpe: " + ", ".join(f"{s} {w * 100:.0f}%" for s, w in top if w > 0.01) +
                f"\nMínima varianza: {mk['minvar'][0] * 100:.1f}% de volatilidad. Es una referencia matemática, "
                "no una recomendación.")
        if origin == "api" and "enviar" not in [a.lower() for a in args]:
            return text
        try:
            out = charts.frontier_card(r, settings.REPORTS_DIR / "frontera.png")
        except Exception as e:
            return text + f"\n(No pude dibujar la gráfica: {e})"
        self.n.photo(str(out), text.split("\n")[0])
        return "" if origin == "local" else text + "\n(La gráfica ya se le envió al usuario.)"

    def risk_week_line(self) -> str:
        """Línea para el resumen del viernes: score y cambio vs hace una semana."""
        cache = self._risk_cache()
        scores = cache.get("scores") or {}
        last = cache.get("last")
        if not last or not scores:
            return ""
        today = last["score"]["score"]
        week_ago = (date.fromisoformat(last["date"]) - timedelta(days=7)).isoformat()
        older = [v for d, v in scores.items() if d <= week_ago]
        chg = f" ({today - older[-1]:+.0f} vs hace una semana)" if older else ""
        return f"🧭 Score de riesgo: {today:.0f}/100 — {last['score']['label']}{chg}"

    def _job_risk(self):
        if not self.portfolio.has_any():
            return
        prev = (self._risk_cache().get("last") or {})
        r = self.risk_result(force=True)
        sc = r["score"]
        old = (prev.get("score") or {})
        msgs = []
        if old.get("label") and old["label"] != sc["label"]:
            msgs.append(f"🧭 Tu score de riesgo pasó de {old['score']:.0f} ({old['label']}) a "
                        f"{sc['score']:.0f} ({sc['label']}).")
        g, pg = r.get("garch"), prev.get("garch")
        if g and g["vol_long"] and g["vol_now"] / g["vol_long"] >= 1.5 and not (
                pg and pg.get("vol_long") and pg["vol_now"] / pg["vol_long"] >= 1.5):
            msgs.append(f"🌪 La volatilidad de tu portafolio se disparó: hoy {g['vol_now'] * 100:.0f}% anual vs "
                        f"{g['vol_long'] * 100:.0f}% normal (GARCH).")
        if msgs:
            self.n.notify("\n".join(msgs) + "\nVer: /riesgo", kind="info")

    # ------------------------------------------------------------ tareas diarias
    def _job_snapshot(self):
        if self.portfolio.has_any():
            self.history.snapshot(valuate(self.portfolio, self.market, self.fx))

    def _job_earnings(self):
        if not self.calendar.available:
            return
        day = next_trading_day(date.today())
        syms = self.calendar.earnings_on(day)
        if not syms:
            return
        held = {p["symbol"]: p for p in self.portfolio.positions()}
        parts = []
        for s in syms:
            p = held.get(s)
            parts.append(f"• {s}" + (f" — tienes {p['qty']:g} títulos ({p['account']})" if p else " — en tu lista"))
        when = "mañana" if (day - date.today()).days == 1 else f"el {fdate(day)}"
        self.n.notify(f"📅 Reportan resultados {when} ({fdate(day)}):\n" + "\n".join(parts) +
                      "\nSuelen moverse fuerte ese día. Si quieres un aviso: /alerta SÍMBOLO ±5%",
                      kind="info")

    def _cmd_sync(self) -> str:
        if not self.mdsync.configured():
            return ("Para copiar tu base a MotherDuck pon MOTHERDUCK_TOKEN en el .env (y opcional "
                    "MOTHERDUCK_DB, por defecto «nova») y reinicia Nova.")
        try:
            r = self.mdsync.run()
        except MotherDuckError as e:
            return f"✗ No pude copiar a MotherDuck: {e}"
        return (f"✓ Copiado a MotherDuck (base «{self.mdsync.database}»): {r['rows']:,} filas en "
                f"{r['tables']} tablas, {r['seconds']} s.")

    def _job_motherduck(self):
        try:
            self.mdsync.run()
        except MotherDuckError as e:
            self.n.notify(f"⚠ La copia nocturna a MotherDuck falló: {e}\nTus datos están bien en el servidor; "
                          "reintenta con /sincronizar.", kind="info")

    def _job_backup(self):
        if self.portfolio.has_any() or self.watchlist.symbols():
            self.n.document(make_backup(), "🗄 Respaldo semanal de tus datos de Nova")

    def _agenda_section(self, kind: str, today) -> tuple[str, str]:
        """Agenda para los resúmenes: eventos de tus acciones + agenda macro (búsqueda web)."""
        if kind == "lunes":
            start, label = monday_of(today), "esta semana"
        else:
            start, label = monday_of(today) + timedelta(days=7), "la próxima semana"
        lines = []
        if self.calendar.available:
            for e in self.calendar.upcoming(days=6, start=start):
                icon = "📊" if e["kind"] == "resultados" else "💵"
                lines.append(f"{icon} {fdate(e['date'])} — {e['symbol']}: {e['kind']}")
        macro = ""
        if kind == "lunes" and self.brain and self.brain.is_ready():
            end = start + timedelta(days=4)
            macro = self.brain.complete(
                "Eres analista de mercados. Respondes en español de México, texto plano sin Markdown.",
                f"Busca en internet la agenda económica de la semana del {start:%d/%m/%Y} al {end:%d/%m/%Y} "
                "que puede mover la bolsa de EE.UU. y de México: decisiones de la Fed o Banxico, inflación "
                "(CPI/PCE de EE.UU., INPC de México), empleo (nóminas), PIB y reportes de empresas muy grandes. "
                "Responde SOLO con máximo 8 líneas con el formato '• día — evento (país)'. Incluye solo eventos "
                "de esa semana que aparezcan en las fuentes; si no encuentras nada confiable, responde 'sin datos'.",
                max_tokens=700, fast=False, web=True)
            if "sin datos" in macro.lower()[:40]:
                macro = ""
        if not lines and not macro:
            return "", ""
        t = [f"📅 Agenda de {label}:"]
        if lines:
            t += ["Tus acciones:"] + lines
        if macro:
            from core.ai_brain import _clean_markdown
            t += ["Economía:", _clean_markdown(macro)]
        if kind == "viernes" and self.portfolio.has_any():
            try:
                r = analyze(valuate(self.portfolio, self.market, self.fx), self.fx, self.calendar)
                t += ["", risk_oneliner(r)]
                line = self.risk_week_line()
                if line:
                    t.append(line)
            except Exception:
                pass
        text = "\n".join(t)
        body = "<br>".join(_html.escape(x) for x in t[1:])
        html_block = (f"<h2 style='font-size:16px;margin:22px 0 8px'>📅 Agenda de {_html.escape(label)}</h2>"
                      f"<div style='background:#fff;border-radius:10px;padding:12px 14px;line-height:1.6'>{body}</div>")
        return text, html_block

    def _cmd_fixed(self, args) -> str:
        """/rentafija  -> lista ·  /rentafija Nombre monto [tasa%] [AAAA-MM-DD] [MXN|USD]"""
        from services.portfolio import fixed_text_rows
        if not args:
            val = valuate(self.portfolio, self.market, self.fx)
            out = []
            for name, a in val["accounts"].items():
                if a.get("fixed"):
                    out += [f"🏦 {name}: {money(a['fixed_value'], a['currency'])}"] + fixed_text_rows(a["fixed"], a["currency"])
            if not out:
                return ("No tienes renta fija cargada. Mándame el estado de cuenta (CETESdirecto, GBM, Nu, "
                        "pagarés...) o agrégala a mano:\n/rentafija CETES 50000 10.5% 2027-03-15\n"
                        "/rentafija \"Cajita Nu\" 25000 9%")
            return "🏛 Tu renta fija (valor estimado hoy):\n" + "\n".join(out) + \
                "\n\nQuitar: /quitarrentafija Nombre"
        import re
        text = " ".join(args)
        m = re.match(r'^\s*"([^"]+)"\s*(.*)$', text)
        name, rest = (m.group(1), m.group(2)) if m else (args[0], " ".join(args[1:]))
        nums = re.findall(r"(\d[\d,]*(?:\.\d+)?)(%?)", re.sub(r"\d{4}-\d{2}-\d{2}", "", rest))
        amount = next((float(n.replace(",", "")) for n, pc in nums if not pc), None)
        rate = next((float(n.replace(",", "")) for n, pc in nums if pc), None)
        mat = re.search(r"(\d{4}-\d{2}-\d{2})", rest)
        cur = "USD" if re.search(r"\busd\b|d[oó]lares", rest, re.I) else "MXN"
        if not amount:
            return ("Uso: /rentafija Nombre MONTO [tasa%] [vencimiento AAAA-MM-DD] [USD]\n"
                    "Ej.: /rentafija CETES 50000 10.5% 2027-03-15")
        acct = self.portfolio.add_fixed(name, amount, rate, mat.group(1) if mat else "", cur)
        return (f"✓ {name}: {money(amount, cur)}" + (f" al {rate:g}% anual" if rate else "") +
                (f", vence {mat.group(1)}" if mat else "") + f" en «{acct}».")

    def _cmd_position(self, args) -> str:
        usage = ("Uso: /posicion SÍMBOLO CANTIDAD COSTO_PROMEDIO [MXN|USD]\n"
                 "Ej.: /posicion AAPL 3 4200 MXN   ·   /posicion VOO 2 480.5 USD\n"
                 "Cantidad 0 = quitarla.")
        if len(args) < 2:
            return usage
        try:
            qty = float(args[1].replace(",", ""))
            cost = float(args[2].replace(",", "").replace("$", "")) if len(args) > 2 else 0.0
        except ValueError:
            return usage
        cur = (args[3] if len(args) > 3 else "MXN").upper()
        if cur not in ("MXN", "USD"):
            return "La moneda debe ser MXN o USD.\n" + usage
        res = self.market.resolve(args[0])
        sym, name = res if res else (args[0].upper(), "")
        acct = self.portfolio.upsert(sym, qty, cost, cur, name=name)
        if qty > 0:
            self.watchlist.add(sym, name)
        return (f"✓ {sym}: {qty:g} títulos a {cost:,.2f} {cur} en la cuenta «{acct}»."
                if qty > 0 else f"✓ Quité {sym} de «{acct}».") + \
            ("" if res else "\n⚠ No pude validar el símbolo en Yahoo.")

    # ------------------------------------------------------------ estados de cuenta
    def analyze_statement(self, data: bytes, filename: str, mime: str = "",
                          password: str | None = None) -> dict:
        """Lee el estado de cuenta y valida los símbolos. Lanza StatementError."""
        parsed = parse_statement(self.brain, data, filename, mime, password)
        for a in parsed["accounts"]:
            for p in a["positions"]:
                res = self.market.resolve(p["symbol"])
                if res:
                    p["symbol"], yname = res
                    p["name"] = p["name"] or yname
                else:
                    p["unverified"] = True
        return parsed

    def save_statement(self, parsed: dict) -> str:
        new_movs, older, updated = 0, [], 0
        info = self.portfolio.accounts()
        for a in parsed["accounts"]:
            added = self.ledger.add_statement(a)            # movimientos y cortes: siempre
            new_movs += added["movements"]
            if not a["positions"] and not a.get("fixed_income"):
                continue
            prev = (info.get(a["label"]) or {}).get("as_of") or ""
            if prev and a.get("as_of") and a["as_of"] < prev:
                older.append(f"{a['label']} ({a['as_of']})")  # estado viejo: no pisa las posiciones de hoy
                continue
            self.portfolio.replace_account(a["label"], a["currency"], a["positions"],
                                           as_of=a["as_of"], cash=a["cash"],
                                           fixed_income=a.get("fixed_income"))
            updated += 1
            for p in a["positions"]:
                self.watchlist.add(p["symbol"], p.get("name", ""))
        threading.Thread(target=self.mood.refresh, daemon=True).start()
        msg = "✅ Guardado."
        if new_movs:
            msg += f" Registré {new_movs} movimiento(s) nuevo(s) para tu rendimiento real: /rendimiento"
        if older:
            msg += ("\nEra un estado más viejo que el que ya tenía de " + ", ".join(older)
                    + ": guardé sus movimientos pero no cambié tus posiciones actuales.")
        if not updated:
            return msg
        out = self.command("/portafolio", origin="telegram")     # manda la tarjeta consolidada
        return msg + (" Te mandé cómo quedó tu portafolio." if not out else "\n\n" + out)

    def _portfolio_section(self, kind: str, today) -> tuple[str, str]:
        """Bloque de portafolio para los resúmenes semanales: (texto, html)."""
        if not self.portfolio.has_positions():
            return "", ""
        chg = change_since(self.portfolio, self.market, self.fx, monday_of(today))
        label = "vs el cierre de la semana pasada" if kind == "lunes" else "esta semana"
        text = weekly_text(chg, label)
        body = "<br>".join(_html.escape(x) for x in text.splitlines()[1:])
        html_block = (f"<h2 style='font-size:16px;margin:22px 0 8px'>💼 Tu portafolio {_html.escape(label)}</h2>"
                      f"<div style='background:#fff;border-radius:10px;padding:12px 14px;line-height:1.6'>{body}</div>")
        return text, html_block

    # ------------------------------------------------------------ helpers
    def watchlist_text(self) -> str:
        items = self.watchlist.items()
        if not items:
            return "Tu lista está vacía. Agrega con /agregar AAPL WALMEX.MX"
        lines = [f"• {i['symbol']}" + (f" — {i['name']}" if i.get("name") else "") for i in items]
        return "Tu lista de acciones:\n" + "\n".join(lines)

    def watchlist_add(self, symbols) -> str:
        if isinstance(symbols, str):
            symbols = symbols.replace(",", " ").split()
        out = []
        for raw in symbols:
            res = self.market.resolve(raw)
            if not res:
                err = self.market.last_error
                if "no encontrado" in err or "No data" in err or "delisted" in err.lower():
                    out.append(f"✗ {raw.upper()}: no existe en Yahoo Finance "
                               "(¿es de la BMV? prueba con .MX, ej. WALMEX.MX)")
                else:
                    sym = raw.upper().strip().lstrip("$")
                    self.watchlist.add(sym, "")
                    out.append(f"⚠ {sym}: no pude validarlo ({err[:80]}). Lo agregué tal cual; "
                               "revisa con /diagnostico.")
                continue
            sym, name = res
            out.append(f"✓ {sym} — {name}" if self.watchlist.add(sym, name)
                       else f"• {sym} ya estaba en tu lista")
        threading.Thread(target=self.mood.refresh, daemon=True).start()
        return "\n".join(out) or "No recibí símbolos."

    def watchlist_remove(self, symbols) -> str:
        if isinstance(symbols, str):
            symbols = symbols.replace(",", " ").split()
        out = [f"✓ quité {s.upper()}" if self.watchlist.remove(s) else f"• {s.upper()} no estaba en tu lista"
               for s in symbols]
        return "\n".join(out) or "No recibí símbolos."

    def quotes_text(self, symbols=None) -> str:
        if isinstance(symbols, str):
            symbols = symbols.replace(",", " ").split()
        symbols = [s.upper() for s in (symbols or self.watchlist.symbols())]
        if not symbols:
            return "Tu lista está vacía. Agrega con /agregar AAPL"
        rows, errs = [], []
        for s in symbols:
            try:
                q = self.market.quote(s)
                chg = f"{q['change_pct']:+.2f}%" if q["change_pct"] is not None else "—"
                mark = "ᴳ" if q.get("source") == "Google Finance" else " "
                rows.append(f"{q['symbol'][:10]:<11}{q['price']:>10,.2f}{mark}{q['currency']:<4}{chg:>8}")
            except MarketDataError as e:
                errs.append(f"{s}: {e}")
        text = ""
        if rows:
            text = "```\n" + f"{'Símbolo':<11}{'Precio':>10}{'':5}{'Día':>8}\n" + "\n".join(rows) + "\n```"
        if errs:
            text += "\nSin datos: " + "; ".join(errs)
        src = "Yahoo Finance; ᴳ = Google Finance" if self.gfinance.available else "Yahoo Finance"
        return text + f"\n({src}, puede tener retraso.)"

    def diagnostics(self) -> str:
        from services.rss import fetch_feed, google_news_url, yahoo_ticker_feed
        lines = ["🩺 Diagnóstico:"]
        try:
            q = self.market.quote("AAPL")
            lines.append(f"✓ Precios Yahoo: AAPL {q['price']:.2f} {q['currency']}")
        except Exception as e:
            lines.append(f"✗ Precios Yahoo: {e}\n   → instala el respaldo: python -m pip install yfinance")
        for label, url in (("Google News", google_news_url("bolsa")),
                           ("Yahoo Finance RSS", yahoo_ticker_feed("AAPL"))):
            n = len(fetch_feed(url))
            lines.append(f"{'✓' if n else '✗'} {label}: {n} titulares")
        ready = bool(self.brain and self.brain.is_ready())
        problem = settings.api_key_problem()
        lines.append(f"{'✓' if ready and not problem else '✗'} IA (Claude) "
                     f"{'lista' if ready and not problem else (problem or 'sin configurar')}")
        lines.append(f"• Modelos: {settings.AI_MODEL} ({settings.AI_EFFORT}) · noticias {settings.AI_MODEL_FAST} "
                     f"({settings.AI_EFFORT_FAST})"
                     + (f" — actualizados: {', '.join(settings.MODEL_UPGRADES)}" if settings.MODEL_UPGRADES else ""))
        lines.append(f"• {AI_USAGE.oneliner()} → /saldo")
        try:
            base = db.main_db()
            size = base.path.stat().st_size / 1e6
            lines.append(f"✓ Base de datos: {base.path.name} · {size:.1f} MB · "
                         f"{base.count('movements')} movimientos · {base.count('news', None)} noticias")
        except Exception as e:
            lines.append(f"✗ Base de datos: {e}")
        lines.append(self.mdsync.status_line())
        mail_ok = bool(settings.EMAIL_ADDRESS and settings.EMAIL_APP_PASSWORD)
        lines.append(f"{'✓' if mail_ok else '•'} Correo para resúmenes: "
                     f"{settings.REPORT_EMAIL_TO if mail_ok and settings.REPORT_BY_EMAIL else 'no'}")
        h1, m1 = settings.MONDAY_REPORT_TIME
        h2, m2 = settings.FRIDAY_REPORT_TIME
        lines.append(f"• Resúmenes: lunes {h1:02d}:{m1:02d} y viernes {h2:02d}:{m2:02d} "
                     f"(hora del {'servidor' if settings.RUNNING_ON_SERVER else 'equipo'}: "
                     f"{time.strftime('%H:%M %Z')})")
        import importlib.util
        lines.append(f"{'✓' if self.calendar.available else '✗'} Calendario y dividendos (yfinance)")
        if self.banxico.available:
            try:
                lines.append(f"✓ Banxico: CETES 28 = {self.banxico.cetes28():.2f}%")
            except Exception as e:
                lines.append(f"✗ Banxico: {e}")
        else:
            lines.append("• Banxico: falta BANXICO_TOKEN (CETES e inflación para /riesgo)")
        if self.gfinance.available:
            rows = self.gfinance.rows()
            ok = sum(1 for r in rows.values() if r["price"])
            lines.append(f"{'✓' if ok else '✗'} Google Finance (hoja): {ok} precio(s) BMV"
                         + (f" — {self.gfinance.last_error}" if self.gfinance.last_error else ""))
        else:
            lines.append("• Google Finance: sin hoja (precios BMV solo de Yahoo) → /hojaprecios")
        has_sci = all(importlib.util.find_spec(m) is not None for m in ("numpy", "scipy"))
        lines.append("✓ Motor de riesgo (numpy/scipy)" if has_sci else "✗ Motor de riesgo: falta numpy/scipy")
        has_mpl = importlib.util.find_spec("matplotlib") is not None
        lines.append("✓ Gráficas (matplotlib)" if has_mpl else "✗ Gráficas: falta matplotlib")
        lines.append(f"• Lista: {', '.join(self.watchlist.symbols()) or '(vacía)'}")
        lines.append(f"• Avisos: impacto ≥ {settings.MARKET_ALERT_MIN_IMPACT}, máx "
                     f"{settings.MARKET_ALERTS_PER_HOUR}/hora, cada "
                     f"{max(120, settings.MARKET_NEWS_INTERVAL) // 60} min")
        return "\n".join(lines)

    # ------------------------------------------------------------ avisos
    def _on_market_alert(self, items):
        top = items[0]
        arrow = {"alcista": "▲ ", "bajista": "▼ "}.get(top.direction, "")
        assets = f"\n[{', '.join(top.assets[:3])}]" if top.assets else ""
        why = f"\n{top.why}" if top.why else ""
        more = f"\n(+{len(items) - 1} más en el chat)" if len(items) > 1 else ""
        bubble = f"📈 {arrow}{top.title}{assets}{why}{more}"
        chat = "📈 Noticias que pueden mover la bolsa:\n" + "\n\n".join(
            format_item(n, with_link=True) for n in items)
        self._push_event("market", bubble, chat)
        self.n.notify(bubble, kind="market", chat_text=chat, item_keys=[n.key for n in items])

    def _on_price_alert(self, alert: dict, quote: dict, value: float):
        text = trigger_text(alert, quote, value)
        self._push_event("alert", text, text)
        buttons = None
        if alert["kind"] == "price":
            buttons = [[("🔁 Avisarme otra vez", f"pa:re:{alert['id']}"), ("🗑 Listo", f"pa:del:{alert['id']}")]]
        self.n.notify(text, kind="alert", important=True, buttons=buttons)

    def _on_report(self, report, auto: bool):
        if auto:
            self._push_event("report", f"{report.title.split(' — ')[0]} listo. Tócame para verlo.",
                             report.text)
        self.n.report(report, auto)
