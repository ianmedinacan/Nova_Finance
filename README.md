# 🔵 Nova — asistente de inversiones con IA

Nova lee mis estados de cuenta de varias casas de bolsa, los consolida en un solo portafolio (pesos y dólares)
y lo analiza: **rendimiento real**, **riesgo cuantitativo** y **optimización de portafolio**. Le hablo por
**Telegram** en lenguaje natural; Claude (API de Anthropic) decide qué herramienta usar y responde con mis
datos reales. Corre 24/7 en un VPS de 1 vCPU / 1 GB con Docker.

> **English summary.** Nova is a personal investment assistant: it parses brokerage statements (PDF/Excel/
> screenshots) with an LLM, consolidates holdings across MXN/USD accounts, and computes money-weighted returns
> (XIRR) against S&P 500, IPC and CETES, a 0–100 risk score (historical/parametric/Monte Carlo VaR & CVaR,
> GARCH(1,1), CAPM beta, tracking error, HHI) and a Markowitz efficient frontier with Ledoit-Wolf shrinkage and
> Rockafellar-Uryasev min-CVaR. It's a Telegram bot backed by Claude tool use, SQLite (WAL) and a nightly
> MotherDuck/DuckDB sync, running in Docker on a 1 vCPU VPS.

🎬 **Demo (1 min, datos ficticios):** [docs/Nova_demo.mp4](docs/Nova_demo.mp4)

| Portafolio consolidado | Rendimiento real | Score de riesgo | Frontera eficiente |
|---|---|---|---|
| ![](docs/img/portafolio.png) | ![](docs/img/rendimiento.png) | ![](docs/img/riesgo.png) | ![](docs/img/frontera.png) |

*Todas las imágenes usan un portafolio ficticio.*

---

## Qué hace

**💼 Portafolio y rendimiento**
- Lee estados de cuenta en PDF, captura o Excel con Claude (incluye PDFs con encabezados no estándar) y
  extrae posiciones, renta fija, movimientos, cortes y la tabla de rendimiento mensual.
- Bitácora de movimientos sin duplicados (llave por cuenta, fecha, tipo, folio, monto y emisora).
- **TIR (XIRR)** que respeta cuándo entró y salió el dinero, y comparación justa: *el mismo flujo de dinero,
  en las mismas fechas*, invertido en S&P 500 (en pesos), IPC y CETES (índice construido con tasas de Banxico).
- Rendimiento mensual ponderado por tiempo (TWR), dividendos, distribuciones de FIBRAs, reembolsos de capital,
  ISR retenido y estimado (art. 129 LISR) y comisiones.
- `/totales dividendos FUNO 2026 por=mes`: sumas exactas con SQL; Claude usa la misma consulta como herramienta.

**🧭 Riesgo y optimización** (`services/risk_engine.py`, numpy + scipy)
- Volatilidad histórica y **GARCH(1,1)** por máxima verosimilitud (régimen actual vs largo plazo).
- **VaR / CVaR** al 95% y 99%, a 1 día y 1 mes: histórico, normal y **Monte Carlo** con colas t de Student.
- **CAPM**: beta, alfa de Jensen, Sharpe, Sortino, tracking error y ratio de información vs S&P 500 en pesos.
- Covarianza con contracción **Ledoit-Wolf**; concentración (HHI); contribución de cada activo al riesgo.
- **Markowitz**: frontera eficiente sin cortos y con tope por activo; mínima varianza y máximo Sharpe.
- **Mínimo CVaR** por programación lineal (Rockafellar-Uryasev).
- Estrés histórico (COVID 2020, alzas de tasas 2022, aranceles 2025) e inflación de México (INPC).
- **Score 0–100** = promedio ponderado de volatilidad (30%), CVaR (25%), concentración (15%), beta (10%),
  tracking error (10%) y régimen GARCH (10%).

**📈 Mercado e IA**
- Precios de Yahoo y de la BMV vía una hoja de Google Finance publicada como CSV; CETES e INPC de la API SIE de Banxico.
- Noticias por RSS calificadas del 1 al 5 por Claude, alertas solo de lo urgente y resumen nocturno con contexto geopolítico.
- Chat con Claude y **24 herramientas** (tool use): portafolio, rendimiento, riesgo, alertas, gráficas, totales…
- Control de costo: Haiku/Sonnet según la tarea, *effort* ajustable, caché de prompts y seguimiento de gasto con aviso de saldo bajo.

## Arquitectura

```
Telegram ─┐                        ┌─ Claude API (tool use)
          ├─▶ núcleo Python ───────┼─ motor cuantitativo (numpy/scipy)
Orbe PC ──┘   (Docker, VPS)        └─ Yahoo · Google Finance · Banxico SIE · RSS
                   │
                   ▼
            SQLite (WAL, 16 tablas) ──▶ MotherDuck (copia nocturna con DuckDB)
```

| Carpeta | Qué hay |
|---|---|
| `core/` | `bot_core.py` (comandos, tareas programadas, herramientas), `ai_brain.py` (Claude, tool use, caché) |
| `services/` | `risk_engine.py`, `performance.py`, `ledger.py`, `ledger_query.py`, `statement_parser.py`, `portfolio.py`, `charts.py`, `db.py`, `motherduck.py`, `banxico.py`, `gfinance.py`, `market_news.py`… |
| `server.py` | servidor 24/7: Telegram (menú con botones) + API privada para el orbe |
| `ui/`, `main.py` | orbe de escritorio (Windows, customtkinter) |
| `tests/` | 18 suites con mercados, Banxico y Telegram falsos (no gastan API) |
| `docs/` | demo, capturas y [guía de uso](docs/GUIA_DE_USO.md) |

**Decisiones de diseño**
- **SQLite en modo WAL** con transacciones «todo o nada», escritura incremental y columna `user` lista para
  multiusuario. Migración automática desde los JSON de versiones anteriores con respaldo previo y verificación de conteos.
- La base hace las sumas (`GROUP BY`) y Python solo convierte a pesos con el tipo de cambio de cada día.
- **MotherDuck como copia analítica**, no como base operativa: Nova funciona sin internet hacia MotherDuck.
- Cálculo de riesgo en ~1–5 s y ~60 MB en 1 vCPU; resultados en caché diaria.

## Correr el proyecto

```bash
git clone <este repo> && cd nova
cp .env.example .env          # pon tus claves: ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, BANXICO_TOKEN (opcional)…
docker compose up -d --build  # servidor + Telegram
```

Guía completa del servidor: [DEPLOY.md](DEPLOY.md) · Uso y comandos: [docs/GUIA_DE_USO.md](docs/GUIA_DE_USO.md)

**Pruebas**

```bash
python -m pip install -r requirements-dev.txt
python tests/run_all.py
```

## Stack

Python 3.12 · numpy · scipy · matplotlib · SQLite · DuckDB / MotherDuck · Claude API (Anthropic) ·
Telegram Bot API · Docker · Tailscale · pypdf · openpyxl · feedparser

---

*Proyecto personal. No es asesoría financiera: Nova da datos y contexto; las decisiones son de cada quien.*
