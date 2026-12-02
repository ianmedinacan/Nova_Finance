"""
core/ai_brain.py
----------------
El "cerebro" de Nova: conversa con Claude y decide qué herramienta usar
(precios, portafolio, alertas, recordatorios, clima...). Además usa la
búsqueda web de Claude para preguntas de actualidad ("¿por qué cayó
Banorte hoy?").

Flujo del tool calling:
  1. Le pasamos a Claude las herramientas disponibles.
  2. Claude responde con texto o pide una herramienta.
  3. Ejecutamos la herramienta (función de Python) y le devolvemos el resultado.
  4. Claude redacta la respuesta final.
La búsqueda web es una herramienta "de servidor": la ejecuta Anthropic, no nosotros.
"""

import json
import os
import re
import threading
import time

from config import settings
from services.ai_usage import TRACKER


def _strip_prose(text: str) -> str:
    """Quita el Markdown del texto NORMAL (no del código)."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*]\s+", "• ", text, flags=re.MULTILINE)
    return text.replace("**", "")


def _clean_markdown(text: str) -> str:
    """Limpia Markdown del texto normal pero conserva los bloques ``` (tablas/código)."""
    parts = re.split(r"(```.*?```)", text, flags=re.S)
    return "".join(p if p.startswith("```") and p.endswith("```") else _strip_prose(p)
                   for p in parts).strip()


def _obj(props: dict | None = None, required: list | None = None) -> dict:
    schema = {"type": "object", "properties": props or {}}
    if required:
        schema["required"] = required
    return schema


_SYMBOLS = {"type": "array", "items": {"type": "string"}}

TOOLS_SCHEMA = [
    {"name": "create_reminder", "description": "Crea un recordatorio que avisará dentro de X minutos.",
     "input_schema": _obj({"message": {"type": "string"}, "minutes": {"type": "number"}},
                          ["message", "minutes"])},
    {"name": "get_weather", "description": "Clima actual de una ciudad.",
     "input_schema": _obj({"city": {"type": "string"}})},
    {"name": "get_time", "description": "Fecha y hora actual.", "input_schema": _obj()},
    {"name": "do_not_disturb", "description": "Silencia los avisos X minutos (0 = reactivar).",
     "input_schema": _obj({"minutes": {"type": "integer"}}, ["minutes"])},
    {"name": "get_portfolio",
     "description": "Portafolio real del usuario por cuenta (cada una en su moneda: pesos o dólares): "
                    "acciones, renta fija (CETES, bonos, pagarés...), efectivo, ganancia, cambio del día y total.",
     "input_schema": _obj()},
    {"name": "get_stock_quotes",
     "description": "Precio actual y variación del día. Sin símbolos = la lista del usuario. "
                    "Símbolos de Yahoo (BMV con .MX).",
     "input_schema": _obj({"symbols": _SYMBOLS})},
    {"name": "get_market_news", "description": "Noticias recientes que pueden mover la bolsa, ya calificadas.",
     "input_schema": _obj({"hours": {"type": "number"}})},
    {"name": "get_performance",
     "description": "Rendimiento REAL del portafolio con los estados de cuenta: TIR (considera aportaciones y "
                    "retiros), comparación con S&P 500, IPC y CETES con el mismo dinero y fechas, rendimiento "
                    "por mes del año, dividendos y distribuciones cobrados, ISR retenido, ventas del año e ISR "
                    "estimado.",
     "input_schema": _obj()},
    {"name": "get_news_digest",
     "description": "Resumen de noticias del día: las más importantes con su link, resumen geopolítico y "
                    "qué vigilar mañana. Úsalo si piden las noticias del día o un resumen.",
     "input_schema": _obj()},
    {"name": "query_movements",
     "description": "Suma EXACTA de movimientos de la bitácora (estados de cuenta), calculada por la base de "
                    "datos. Úsala para preguntas concretas de '¿cuánto…?': dividendos o distribuciones de una "
                    "emisora, ingresos de un año o por mes, aportaciones y retiros, compras, ventas, comisiones o "
                    "ISR retenido. Es más precisa y barata que get_performance; usa get_performance solo para "
                    "TIR y comparación con índices. Montos en su moneda original.",
     "input_schema": _obj({
         "types": {"type": "array", "items": {"type": "string", "enum": [
             "deposit", "withdrawal", "buy", "sell", "dividend", "distribution", "capital_return", "interest",
             "tax", "fee", "other"]},
             "description": "Vacío = ingresos (dividend, distribution, capital_return, interest). "
                            "Comisiones = ['fee','buy','sell']."},
         "symbol": {"type": "string", "description": "Emisora, ej. FUNO11 o AAPL (opcional)"},
         "account": {"type": "string", "description": "Cuenta o parte del nombre (opcional)"},
         "since": {"type": "string", "description": "AAAA-MM-DD (opcional)"},
         "until": {"type": "string", "description": "AAAA-MM-DD (opcional)"},
         "group_by": {"type": "array", "items": {"type": "string",
                                                  "enum": ["month", "year", "symbol", "type", "account"]}}})},
    {"name": "get_calendar",
     "description": "Próximos reportes de resultados y fechas de dividendos de las acciones del usuario.",
     "input_schema": _obj()},
    {"name": "get_dividends",
     "description": "Dividendos de las acciones que tiene el usuario: lo pagado en 12 meses, "
                    "ingreso anual estimado por cuenta y próximas fechas.",
     "input_schema": _obj()},
    {"name": "get_risk",
     "description": "Análisis de riesgo cuantitativo del portafolio (en pesos): score 0-100, volatilidad, "
                    "GARCH, VaR y CVaR (95/99%, 1 día y 1 mes), beta/alfa CAPM y tracking error vs S&P 500, "
                    "Sharpe, inflación de México, Markowitz, escenarios de estrés, concentración y sectores.",
     "input_schema": _obj()},
    {"name": "send_risk_chart",
     "description": "Envía al usuario la tarjeta visual de su score de riesgo y devuelve el análisis.",
     "input_schema": _obj()},
    {"name": "send_frontier_chart",
     "description": "Envía la gráfica de la frontera eficiente de Markowitz (su portafolio vs mínima varianza "
                    "y máximo Sharpe) y devuelve los pesos de referencia.",
     "input_schema": _obj()},
    {"name": "send_portfolio_chart",
     "description": "Envía una gráfica del rendimiento del portafolio vs S&P 500 e IPC.",
     "input_schema": _obj({"days": {"type": "integer", "description": "30, 90, 180 o 365"}})},
    {"name": "send_distribution_chart",
     "description": "Envía una gráfica de pastel con la distribución del portafolio por sector, renta fija "
                    "y efectivo, y devuelve las cifras.",
     "input_schema": _obj()},
    {"name": "set_price_alert",
     "description": "Crea una alerta que avisa cuando una acción cruza un precio o se mueve cierto % en el día.",
     "input_schema": _obj({"symbol": {"type": "string"},
                           "condition": {"type": "string",
                                         "description": "'< 150', '> 200', '< 3500 MXN', '-5%', '+3%', '±4%'"}},
                          ["symbol", "condition"])},
    {"name": "list_price_alerts", "description": "Lista las alertas de precio activas.", "input_schema": _obj()},
    {"name": "remove_price_alert", "description": "Quita una alerta por número ('3') o por símbolo ('NVDA').",
     "input_schema": _obj({"target": {"type": "string"}}, ["target"])},
    {"name": "watchlist_show", "description": "Muestra la lista de acciones que el usuario sigue.",
     "input_schema": _obj()},
    {"name": "watchlist_add", "description": "Agrega acciones a la lista (se validan en Yahoo).",
     "input_schema": _obj({"symbols": _SYMBOLS}, ["symbols"])},
    {"name": "watchlist_remove", "description": "Quita acciones de la lista.",
     "input_schema": _obj({"symbols": _SYMBOLS}, ["symbols"])},
    {"name": "weekly_report",
     "description": "Genera ahora el resumen semanal: 'lunes' (arranque) o 'viernes' (cierre).",
     "input_schema": _obj({"kind": {"type": "string", "enum": ["lunes", "viernes"]}}, ["kind"])},
]

WEB_SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 3,
                   "user_location": {"type": "approximate", "country": "MX",
                                     "timezone": "America/Mexico_City"}}


def model_options(model: str, effort: str) -> dict:
    """Parámetros por familia de modelo (van en extra_body para no depender de la versión del SDK).
    - Haiku 5.x: sin razonamiento ("disabled") y esfuerzo bajo.
    - Sonnet 5.x: no acepta "disabled"; "between_tools" responde sin pensar antes.
    - Opus/Fable 5.x: razonamiento adaptativo, solo se baja el esfuerzo.
    - Modelos 4.x: nada (ya respondían sin razonar)."""
    m = (model or "").lower()
    effort = effort if effort in ("low", "medium", "high") else "medium"
    if m.startswith("claude-haiku-5"):
        return {"thinking": {"type": "disabled"}, "output_config": {"effort": effort}}
    if m.startswith("claude-sonnet-5"):
        return {"thinking": {"type": "between_tools"}, "output_config": {"effort": effort}}
    if m.startswith(("claude-opus-5", "claude-fable-5", "claude-mythos-5")):
        return {"output_config": {"effort": effort}}
    return {}


class AIBrain:
    def __init__(self, tool_registry: dict, surface: str = "desktop"):
        self._tools = tool_registry
        self._schema = [t for t in TOOLS_SCHEMA if t["name"] in tool_registry]
        self._web = settings.AI_WEB_SEARCH
        self._client = None
        self._history: list[dict] = []
        self._lock = threading.Lock()
        self._fast_model = settings.AI_MODEL_FAST or settings.AI_MODEL
        # Para el monitoreo: errores seguidos al hablar con la API.
        self.consecutive_errors = 0
        self.first_error_ts = 0.0
        self.last_error = ""
        self.last_ok = 0.0
        self.key_problem = settings.api_key_problem()
        self.last_call_error = ""        # error de la última llamada de complete()
        self.last_stop_reason = ""
        self._opts_ok: dict[str, bool] = {}   # modelos que no aceptan thinking/effort

        where = ("Hablas con el usuario por Telegram desde un servidor." if surface == "telegram"
                 else "Vives en la PC del usuario como un orbe flotante.")
        self._system = (
            f"Eres {settings.ASSISTANT_NAME}, asistente personal de inversiones en español de México. {where} "
            "Eres amable, directo y breve (1-4 frases) salvo que te pidan detalle. "
            "Para bolsa usa las herramientas (portafolio, precios, noticias, calendario, dividendos, "
            "riesgo, alertas, lista); nunca inventes precios ni cifras. Para preguntas de actualidad "
            "(qué pasó hoy, por qué se movió una acción, fechas de eventos) usa web_search y menciona la "
            "fuente. Si el usuario quiere cargar su portafolio, dile que mande su estado de cuenta "
            "(PDF, captura o Excel) por Telegram. No recomiendas comprar ni vender: das datos y contexto "
            "para que el usuario decida. "
            "Al explicar métricas de riesgo (VaR, CVaR, beta, Sharpe, GARCH, frontera eficiente) usa "
            "palabras sencillas y montos en pesos; recuerda que la frontera es una referencia matemática. "
            f"La ciudad por defecto para el clima es {settings.DEFAULT_CITY}. "
            "FORMATO: texto plano sin Markdown (nada de **, # ni guiones de lista). Las tablas o el "
            "código van entre triples comillas invertidas ```."
        )
        if settings.is_ai_configured() and settings.AI_PROVIDER == "anthropic":
            # Si existe ANTHROPIC_AUTH_TOKEN, la librería lo manda EN LUGAR de la clave
            # ("Invalid bearer token"). Nova solo usa ANTHROPIC_API_KEY.
            if os.environ.pop("ANTHROPIC_AUTH_TOKEN", None):
                print("[AIBrain] Ignoré ANTHROPIC_AUTH_TOKEN; uso ANTHROPIC_API_KEY.")
            if self.key_problem:
                print(f"[AIBrain] ⚠ {self.key_problem}")
            try:
                import anthropic
                self._client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
            except Exception as e:
                print(f"[AIBrain] No se pudo iniciar Anthropic: {e}")

    def is_ready(self) -> bool:
        return self._client is not None

    # ------------------------------------------------------------ llamadas
    def _tools_param(self, web: bool) -> list:
        tools = list(self._schema)
        if web and self._web:
            tools.append(WEB_SEARCH_TOOL)
        return tools


    def _create(self, effort: str | None = None, **kw):
        """messages.create con registro de errores y sin búsqueda web si la cuenta no la permite.
        En modelos 5.x apaga el razonamiento previo y fija el esfuerzo (menos tokens = más barato)."""
        model = kw.get("model", "")
        opts = model_options(model, effort or settings.AI_EFFORT) if self._opts_ok.get(model, True) else {}
        if opts:
            kw["extra_body"] = {**kw.get("extra_body", {}), **opts}
        try:
            resp = self._client.messages.create(**kw)
            self.consecutive_errors, self.last_ok, self.first_error_ts = 0, time.time(), 0.0
            try:
                TRACKER.record(kw.get("model", ""), getattr(resp, "usage", None))
            except Exception as e:
                print(f"[AIBrain] consumo: {e}")
            return resp
        except Exception as e:
            msg = str(e)
            if "credit balance" in msg.lower():
                TRACKER.out_of_credit()
            low = msg.lower()
            if opts and any(w in low for w in ("thinking", "output_config", "effort")):
                # Este modelo no acepta esas opciones: sigo sin ellas y lo recuerdo.
                print(f"[AIBrain] {model} no acepta thinking/effort; los quito.")
                self._opts_ok[model] = False
                for k in opts:
                    kw.get("extra_body", {}).pop(k, None)
                if not kw.get("extra_body"):
                    kw.pop("extra_body", None)
                return self._create(**kw)
            if self._web and "web search" in msg.lower() and kw.get("tools"):
                # La organización tiene apagada la búsqueda web: seguimos sin ella.
                print("[AIBrain] búsqueda web no disponible; la desactivo.")
                self._web = False
                kw["tools"] = [t for t in kw["tools"] if t.get("name") != "web_search"] or None
                if kw["tools"] is None:
                    kw.pop("tools")
                return self._create(**kw)
            if not self.consecutive_errors:
                self.first_error_ts = time.time()
            self.consecutive_errors += 1
            self.last_error = msg[:300]
            raise

    def auth_failed(self) -> bool:
        """Error de credenciales: no se arregla solo, hay que avisar de inmediato."""
        e = self.last_error.lower()
        return self.consecutive_errors > 0 and ("authentication_error" in e or "401" in e
                                                 or "permission_error" in e or "credit balance" in e)

    def chat(self, user_text: str) -> str:
        if not self.is_ready():
            return "⚠️ La IA no está configurada (ANTHROPIC_API_KEY en .env). Los comandos con / sí funcionan."
        with self._lock:
            return self._chat_locked(user_text)

    def _chat_locked(self, user_text: str) -> str:
        self._trim_history()
        self._history.append({"role": "user", "content": user_text})
        try:
            for _ in range(8):
                # Instrucciones + herramientas en caché: en cada vuelta de herramientas (y en
                # mensajes seguidos) esa parte fija cuesta ~5-10% de su precio normal.
                response = self._create(model=settings.AI_MODEL, max_tokens=1500,
                                        system=[{"type": "text", "text": self._system,
                                                 "cache_control": {"type": "ephemeral"}}],
                                        tools=self._tools_param(web=True), messages=self._history)
                self._history.append({"role": "assistant", "content": response.content})
                if response.stop_reason == "pause_turn":
                    continue                      # búsqueda larga: se reanuda tal cual
                if response.stop_reason != "tool_use":
                    return self._extract_text(response.content)
                results = []
                for block in response.content:
                    if block.type == "tool_use":
                        results.append({"type": "tool_result", "tool_use_id": block.id,
                                        "content": str(self._run_tool(block.name, block.input))})
                self._history.append({"role": "user", "content": results})
            return "Hice varias consultas pero no logré cerrar la respuesta. Intenta de nuevo."
        except Exception as e:
            self._history.clear()
            return f"Ocurrió un error al hablar con la IA: {e}"

    def _trim_history(self):
        """Solo los últimos AI_HISTORY_TURNS turnos; corta siempre en un mensaje de texto del usuario."""
        max_turns = max(2, settings.AI_HISTORY_TURNS)
        starts = [i for i, m in enumerate(self._history)
                  if m["role"] == "user" and isinstance(m["content"], str)]
        if len(starts) >= max_turns:
            del self._history[:starts[len(starts) - max_turns + 1]]

    def _run_tool(self, name: str, args: dict):
        func = self._tools.get(name)
        if not func:
            return f"Herramienta desconocida: {name}"
        try:
            return func(**args) if args else func()
        except TypeError:
            try:
                return func()
            except Exception as e:
                return f"Error ejecutando {name}: {e}"
        except Exception as e:
            return f"Error ejecutando {name}: {e}"

    @staticmethod
    def _extract_text(content_blocks) -> str:
        parts = [b.text for b in content_blocks if getattr(b, "type", None) == "text"]
        text = "".join(parts).strip()
        return _clean_markdown(text) if text else "(sin respuesta)"

    def complete(self, system: str, user, max_tokens: int = 800, fast: bool = True,
                 web: bool = False, effort: str | None = None) -> str:
        """Llamada única sin historial (noticias, resúmenes, estados de cuenta).
        web=True permite que Claude busque en internet (agenda de la semana)."""
        self.last_call_error, self.last_stop_reason = "", ""
        if not self.is_ready():
            return ""
        models = [self._fast_model, settings.AI_MODEL] if fast else [settings.AI_MODEL]
        last = None
        for model in dict.fromkeys(models):
            try:
                kw = dict(model=model, max_tokens=max_tokens, system=system,
                          messages=[{"role": "user", "content": user}])
                if web and self._web:
                    kw["tools"] = [WEB_SEARCH_TOOL]
                messages = kw["messages"]
                eff = effort or (settings.AI_EFFORT_FAST if fast and model == self._fast_model
                                 else settings.AI_EFFORT)
                for _ in range(4):
                    resp = self._create(effort=eff, **kw)
                    if resp.stop_reason != "pause_turn":
                        break
                    messages.append({"role": "assistant", "content": resp.content})
                if model != self._fast_model and fast:
                    self._fast_model = model
                self.last_stop_reason = resp.stop_reason or ""
                return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
            except Exception as e:
                last = e
                msg = str(e).lower()
                if not ("not_found" in msg or "404" in msg or "model" in msg):
                    break
        print(f"[AIBrain.complete] {last}")
        self.last_call_error = str(last or "error desconocido")
        return ""

    def complete_json(self, system: str, user, max_tokens: int = 1500, fast: bool = True,
                      effort: str | None = None):
        text = self.complete(system, user, max_tokens=max_tokens, fast=fast, effort=effort)
        if not text:
            return None
        first = min([i for i in (text.find("["), text.find("{")) if i != -1] or [0])
        order = (("{", "}"), ("[", "]")) if text[first:first + 1] == "{" else (("[", "]"), ("{", "}"))
        for open_c, close_c in order:
            a, b = text.find(open_c), text.rfind(close_c)
            if a != -1 and b > a:
                try:
                    return json.loads(text[a:b + 1])
                except Exception:
                    continue
        return None

    def complete_json_blocks(self, system: str, blocks: list, max_tokens: int = 4000):
        """JSON a partir de documentos/imágenes (modelo principal: más preciso)."""
        return self.complete_json(system, blocks, max_tokens=max_tokens, fast=False)

    def reset(self):
        with self._lock:
            self._history.clear()
