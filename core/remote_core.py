"""
core/remote_core.py
-------------------
Modo cliente del orbe: cuando el bot corre en tu servidor, el orbe de la PC
no revisa noticias ni hace resúmenes (eso ya lo hace el servidor y te llega
por Telegram). Solo:
  - Manda tus comandos de bolsa al servidor (/lista, /agregar, /cotizar...).
  - Trae las alertas del servidor para mostrarlas en el orbe.
  - Trae el "ánimo" del mercado para pintar el orbe.

Se activa poniendo SERVER_URL y API_TOKEN en el .env de la PC.
"""

import threading

import requests

from config import settings


def _tool_command(**kw) -> str:
    from services.ledger_query import tool_command      # import tardío: el orbe no necesita la bitácora
    return tool_command(**kw)


class RemoteCore:
    def __init__(self, notifier):
        self.n = notifier
        self.brain = None
        self._url = settings.SERVER_URL.rstrip("/")
        self._s = requests.Session()
        self._s.headers["Authorization"] = f"Bearer {settings.API_TOKEN}"
        self._stop = threading.Event()
        self._last_id = None
        self._mood = {"avg": None, "n": 0, "updated": None, "items": [], "open": False}
        self.online = False

    # ---- misma interfaz que BotCore
    def attach_brain(self, brain):
        self.brain = brain

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="remote").start()

    def stop(self):
        self._stop.set()

    def mood_state(self) -> dict:
        return dict(self._mood)

    def tools(self) -> dict:
        def join(symbols):
            return symbols if isinstance(symbols, str) else " ".join(symbols or [])
        return {
            "get_market_news": lambda hours=24: self.command("/mercado", origin="api"),
            "get_news_digest": lambda: self.command("/noticias", origin="api"),
            "get_performance": lambda: self.command("/rendimiento", origin="api"),
            "get_stock_quotes": lambda symbols=None: self.command(f"/cotizar {join(symbols)}".strip(), origin="api"),
            "watchlist_show": lambda: self.command("/lista", origin="api"),
            "watchlist_add": lambda symbols: self.command(f"/agregar {join(symbols)}", origin="api"),
            "watchlist_remove": lambda symbols: self.command(f"/quitar {join(symbols)}", origin="api"),
            "weekly_report": lambda kind="lunes": self.command(f"/resumen {kind}", origin="api"),
            "get_portfolio": lambda: self.command("/portafolio", origin="api"),
            "get_calendar": lambda: self.command("/calendario", origin="api"),
            "get_dividends": lambda: self.command("/dividendos", origin="api"),
            "query_movements": lambda **kw: self.command(_tool_command(**kw), origin="api"),
            "get_risk": lambda: self.command("/riesgo detalle", origin="api"),
            "send_risk_chart": lambda: self.command("/riesgo enviar", origin="api"),
            "send_frontier_chart": lambda: self.command("/frontera enviar", origin="api"),
            "send_portfolio_chart": lambda days=90: self.command(f"/grafica {days}", origin="api")
            + "\n(La gráfica se envió a Telegram.)",
            "send_distribution_chart": lambda: self.command("/distribucion", origin="api")
            + "\n(La gráfica se envió a Telegram.)",
            "set_price_alert": lambda symbol, condition: self.command(f"/alerta {symbol} {condition}", origin="api"),
            "list_price_alerts": lambda: self.command("/alertas", origin="api"),
            "remove_price_alert": lambda target: self.command(f"/quitaralerta {target}", origin="api"),
        }

    def command(self, text: str, origin: str = "local") -> str | None:
        try:
            r = self._s.post(f"{self._url}/api/command", json={"text": text}, timeout=90)
            if r.status_code == 401:
                return "El servidor rechazó la conexión: revisa API_TOKEN en tu .env."
            data = r.json()
            if data.get("unknown"):
                return None
            return data.get("reply", "")
        except Exception as e:
            return f"No pude hablar con el servidor ({settings.SERVER_URL}): {e}"

    # ---- sondeo
    def _loop(self):
        while not self._stop.is_set():
            try:
                self._poll()
                self.online = True
            except Exception as e:
                if self.online:
                    print(f"[Remote] sin conexión: {e}")
                self.online = False
            self._stop.wait(45)

    def _poll(self):
        if self._last_id is None:
            # Primera vez: no repetir alertas viejas.
            r = self._s.get(f"{self._url}/api/events", params={"since": -1}, timeout=15)
            r.raise_for_status()
            self._last_id = r.json().get("last_id", 0)
        else:
            r = self._s.get(f"{self._url}/api/events", params={"since": self._last_id}, timeout=15)
            r.raise_for_status()
            data = r.json()
            for ev in data.get("events", []):
                self._last_id = max(self._last_id, ev["id"])
                kind = ev["kind"] if ev["kind"] in ("market", "alert") else "info"
                self.n.notify(ev["bubble"], kind=kind, important=(kind == "alert"), chat_text=ev["chat"])
        r = self._s.get(f"{self._url}/api/mood", timeout=15)
        if r.ok:
            self._mood = r.json()
            on_mood = getattr(self.n, "on_mood", None)
            if on_mood:
                on_mood(self._mood)
