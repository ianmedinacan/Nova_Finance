"""
config/settings.py
-------------------
Toda la configuración sale del archivo .env (ver .env.example).
Todo tiene un valor por defecto razonable.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"          # portafolio, lista, alertas, historial
REPORTS_DIR = BASE_DIR / "reports"    # resúmenes y gráficas
DATA_DIR.mkdir(exist_ok=True)
REPORTS_DIR.mkdir(exist_ok=True)

load_dotenv(BASE_DIR / ".env", override=True)
VERSION = "9.2"


def _get_bool(key: str, default: bool = False) -> bool:
    return os.getenv(key, str(default)).strip().lower() in ("1", "true", "yes", "si", "sí")


def _get_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, default))
    except (TypeError, ValueError):
        return default


def _get_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, default))
    except (TypeError, ValueError):
        return default


def _get_list(key: str, default: str = "", sep: str = ",") -> list[str]:
    return [x.strip() for x in os.getenv(key, default).split(sep) if x.strip()]


def _get_hhmm(key: str, default: str) -> tuple[int, int]:
    raw = os.getenv(key, default).strip()
    try:
        h, m = raw.split(":")
        return max(0, min(23, int(h))), max(0, min(59, int(m)))
    except Exception:
        h, m = default.split(":")
        return int(h), int(m)


def _get_range_hours(key: str, default: str) -> tuple[int, int] | None:
    raw = os.getenv(key, default).strip().lower()
    if not raw or raw in ("off", "no", "none", "0"):
        return None
    try:
        a, b = raw.split("-")
        return int(a) % 24, int(b) % 24
    except Exception:
        return None


# ----------------- IA (Claude) -----------------
AI_PROVIDER = os.getenv("AI_PROVIDER", "anthropic").strip().lower()
# Se limpian comillas y espacios que a veces se cuelan al copiar la clave.
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip().strip('"').strip("'").strip()


def api_key_problem() -> str:
    """Explica qué está mal con la clave (o "" si se ve bien)."""
    k = ANTHROPIC_API_KEY
    if not k or k.startswith("sk-ant-xxx"):
        return "No hay ANTHROPIC_API_KEY en el .env."
    if k.startswith("apikey_"):
        return ("Tu ANTHROPIC_API_KEY parece el ID de la clave (apikey_…), no la clave secreta. "
                "Crea una nueva en console.anthropic.com → API Keys y copia la que empieza con sk-ant-api…")
    if k.startswith("sk-ant-oat"):
        return ("Tu ANTHROPIC_API_KEY es un token de sesión de Claude (sk-ant-oat…), no una clave de API. "
                "Crea una en console.anthropic.com → API Keys (empieza con sk-ant-api…).")
    if not k.startswith("sk-ant-"):
        return "Tu ANTHROPIC_API_KEY no tiene el formato de una clave de Anthropic (debe empezar con sk-ant-api…)."
    if len(k) < 60:
        return "Tu ANTHROPIC_API_KEY se ve incompleta (muy corta). Cópiala otra vez completa."
    return ""
# Modelos (dic 2026): Sonnet 5.5 para chat/estados/resúmenes y Haiku 5.5 para calificar noticias.
# Si el .env trae los de antes (los de la plantilla vieja), se actualizan solos; para quedarte
# con los que pusiste, agrega AI_KEEP_MODELS=true.
_LEGACY_MODELS = {"claude-sonnet-4-6": "claude-sonnet-5-5", "claude-sonnet-4-5": "claude-sonnet-5-5",
                  "claude-haiku-4-5": "claude-haiku-5-5"}
MODEL_UPGRADES: list[str] = []


def _model(key: str, default: str) -> str:
    v = os.getenv(key, "").strip().strip('"').strip("'") or default
    base = v.split("-2025")[0].split("-2026")[0]          # quita sufijos de fecha
    if base in _LEGACY_MODELS and not _get_bool("AI_KEEP_MODELS", False):
        MODEL_UPGRADES.append(f"{v} → {_LEGACY_MODELS[base]}")
        return _LEGACY_MODELS[base]
    return v


AI_MODEL = _model("AI_MODEL", "claude-sonnet-5-5")
AI_MODEL_FAST = _model("AI_MODEL_FAST", "claude-haiku-5-5")
# Esfuerzo (modelos 5.x): low | medium | high. Menos esfuerzo = menos tokens de salida.
_EFFORTS = ("low", "medium", "high")
AI_EFFORT = os.getenv("AI_EFFORT", "medium").strip().lower()
AI_EFFORT = AI_EFFORT if AI_EFFORT in _EFFORTS else "medium"
AI_EFFORT_FAST = os.getenv("AI_EFFORT_FAST", "low").strip().lower()
AI_EFFORT_FAST = AI_EFFORT_FAST if AI_EFFORT_FAST in _EFFORTS else "low"
AI_HISTORY_TURNS = _get_int("AI_HISTORY_TURNS", 12)
AI_WEB_SEARCH = _get_bool("AI_WEB_SEARCH", True)          # búsqueda web de Claude en el chat

# ----------------- CORREO (solo para enviarte los resúmenes) -----------------
EMAIL_ADDRESS = os.getenv("EMAIL_ADDRESS", "")
EMAIL_APP_PASSWORD = os.getenv("EMAIL_APP_PASSWORD", "")
SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = _get_int("SMTP_PORT", 465)

# ----------------- MERCADO -----------------
MARKET_ENABLED = _get_bool("MARKET_ENABLED", True)
WATCHLIST = _get_list("WATCHLIST", "")
MARKET_NEWS_INTERVAL = _get_int("MARKET_NEWS_INTERVAL", 900)
MARKET_NEWS_FEEDS = _get_list("MARKET_NEWS_FEEDS", "", sep="|")
MARKET_NEWS_USE_AI = _get_bool("MARKET_NEWS_USE_AI", True)
MARKET_ALERT_MIN_IMPACT = max(1, min(5, _get_int("MARKET_ALERT_MIN_IMPACT", 4)))
MARKET_ALERTS_PER_HOUR = _get_int("MARKET_ALERTS_PER_HOUR", 3)
MARKET_NEWS_MAX_AGE_H = _get_float("MARKET_NEWS_MAX_AGE_H", 6)
# Resumen nocturno de noticias (lo más importante + geopolítica, con links).
AI_BALANCE_WARN_USD = _get_float("AI_BALANCE_WARN_USD", 2.0)   # aviso de saldo bajo de Claude (USD)
NEWS_DIGEST_ENABLED = _get_bool("NEWS_DIGEST_ENABLED", True)
NEWS_DIGEST_TIME = _get_hhmm("NEWS_DIGEST_TIME", "21:30")
# Avisos de noticias durante el día: "urgentes" (solo impacto 5), "todas" (como antes,
# desde MARKET_ALERT_MIN_IMPACT) o "no" (solo el resumen de la noche).
NEWS_REALTIME = (os.getenv("NEWS_REALTIME", "urgentes").strip().lower() or "urgentes")

# ----------------- RESÚMENES, CALENDARIO, HISTORIAL -----------------
WEEKLY_REPORTS = _get_bool("WEEKLY_REPORTS", True)
MONDAY_REPORT_TIME = _get_hhmm("MONDAY_REPORT_TIME", "09:30")
FRIDAY_REPORT_TIME = _get_hhmm("FRIDAY_REPORT_TIME", "16:00")
REPORT_BY_EMAIL = _get_bool("REPORT_BY_EMAIL", True)
REPORT_EMAIL_TO = os.getenv("REPORT_EMAIL_TO", "").strip() or EMAIL_ADDRESS
# Aviso la tarde anterior a que reporte resultados una de tus acciones.
EARNINGS_REMINDER_TIME = _get_hhmm("EARNINGS_REMINDER_TIME", "18:30")
# Foto diaria del portafolio (después del cierre) para el historial.
SNAPSHOT_TIME = _get_hhmm("SNAPSHOT_TIME", "15:45")
# Revisión de riesgo: avisar si una sola acción pesa más de este %.
RISK_MAX_POSITION_PCT = _get_float("RISK_MAX_POSITION_PCT", 25)

# ----------------- RIESGO CUANTITATIVO -----------------
# Token gratuito de Banxico (CETES 28 = tasa libre de riesgo, INPC = inflación).
# Pídelo en https://www.banxico.org.mx/SieAPIRest/service/v1/token
# Hoja de Google publicada como CSV con precios GOOGLEFINANCE (BMV). También se puede
# configurar desde Telegram con /hojaprecios LINK.
GFINANCE_CSV_URL = os.getenv("GFINANCE_CSV_URL", "").strip().strip('"').strip("'")
BANXICO_TOKEN = os.getenv("BANXICO_TOKEN", "").strip().strip('"').strip("'")
RISK_LOOKBACK_YEARS = max(1, min(5, _get_int("RISK_LOOKBACK_YEARS", 2)))   # historia para el cálculo
RISK_MC_SIMS = max(5000, min(200000, _get_int("RISK_MC_SIMS", 50000)))     # simulaciones Monte Carlo
RISK_TIME = _get_hhmm("RISK_TIME", "16:15")                                 # cálculo diario tras el cierre

# ----------------- MONITOREO -----------------
HEALTH_ALERTS = _get_bool("HEALTH_ALERTS", True)           # avisarte si algo falla
WEEKLY_BACKUP = _get_bool("WEEKLY_BACKUP", True)           # respaldo de tus datos cada domingo

# ----------------- CLIMA -----------------
DEFAULT_CITY = os.getenv("DEFAULT_CITY", "Mexico City")

# ----------------- VOZ (solo en la PC) -----------------
TTS_ENABLED = _get_bool("TTS_ENABLED", True)
TTS_RATE = _get_int("TTS_RATE", 180)
SPEAK_REMINDERS = _get_bool("SPEAK_REMINDERS", True)
SPEAK_PRICE_ALERTS = _get_bool("SPEAK_PRICE_ALERTS", False)
SPEAK_MARKET_ALERTS = _get_bool("SPEAK_MARKET_ALERTS", False)
SPEAK_GREETINGS = _get_bool("SPEAK_GREETINGS", False)

# ----------------- ORBE -----------------
ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "Nova")
WINDOW_CORNER = os.getenv("WINDOW_CORNER", "bottom-right").strip().lower()
ORB_SIZE = _get_int("ORB_SIZE", 64)
ORB_MOOD = _get_bool("ORB_MOOD", True)
GREET_INTERVAL_MIN = _get_int("GREET_INTERVAL_MIN", 0)
QUIET_HOURS = _get_range_hours("QUIET_HOURS", "22-7")
HIDE_ON_FULLSCREEN = _get_bool("HIDE_ON_FULLSCREEN", True)

# ----------------- SERVIDOR / TELEGRAM -----------------
RUNNING_ON_SERVER = _get_bool("RUNNING_ON_SERVER", False)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_ALLOWED_CHAT_IDS = [int(x) for x in _get_list("TELEGRAM_ALLOWED_CHAT_IDS", "")
                             if x.lstrip("-").isdigit()]
API_TOKEN = os.getenv("API_TOKEN", "").strip()
API_PORT = _get_int("API_PORT", 8787)
API_BIND = os.getenv("API_BIND", "0.0.0.0").strip()
SERVER_URL = os.getenv("SERVER_URL", "").strip()
CLIENT_MODE = bool(SERVER_URL and API_TOKEN and not RUNNING_ON_SERVER)


def in_quiet_hours(hour: int | None = None) -> bool:
    if not QUIET_HOURS:
        return False
    from datetime import datetime
    h = datetime.now().hour if hour is None else hour
    a, b = QUIET_HOURS
    return (a <= h < b) if a < b else (h >= a or h < b)


def is_ai_configured() -> bool:
    if AI_PROVIDER == "anthropic":
        return bool(ANTHROPIC_API_KEY) and not ANTHROPIC_API_KEY.startswith("sk-ant-xxx")
    return False

# --- Base de datos (v9.1) -------------------------------------------------------
NOVA_USER = os.getenv("NOVA_USER", "main").strip() or "main"   # columna `user` (bot compartido a futuro)
NEWS_DB_DAYS = _get_int("NEWS_DB_DAYS", 90)                    # días de noticias guardadas en la base
MOTHERDUCK_TOKEN = os.getenv("MOTHERDUCK_TOKEN", "").strip()
MOTHERDUCK_DB = os.getenv("MOTHERDUCK_DB", "nova").strip() or "nova"
MOTHERDUCK_SYNC_TIME = _get_hhmm("MOTHERDUCK_SYNC_TIME", "23:15")              # copia diaria a MotherDuck
MOTHERDUCK_ENABLED = bool(MOTHERDUCK_TOKEN) and _get_bool("MOTHERDUCK_ENABLED", True)

