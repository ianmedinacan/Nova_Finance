# 🔵 Nova — tu asistente de inversiones

Nova sigue tu portafolio real (en pesos y en dólares), te avisa de lo que de verdad importa y te
manda un resumen cada lunes y viernes. Vive en dos lugares:

- **En un servidor (VPS) 24/7**, hablándote por **Telegram**. → Guía: [DEPLOY.md](../DEPLOY.md)
- **En tu PC** como un **orbe** flotante que cambia de color según cómo va tu portafolio.

No es asesoría financiera: Nova da datos y contexto, tú decides.

---

## ✨ Qué hace

| | |
|---|---|
| 💼 **Portafolio** | Mándale tus estados de cuenta (PDF, captura o Excel) y los carga: acciones, ETFs y **renta fija** (CETES, bonos, pagarés, fondos de deuda, cajitas). Cada cuenta en su moneda + total combinado. |
| 📈 **Gráfica** | `/grafica 3m`: tarjeta estilo app con tu valor, rendimiento vs S&P 500 e IPC, y datos del día. |
| 🥧 **Distribución** | `/distribucion`: pastel por sector con tu renta fija y efectivo, por tipo de activo y tasa promedio de tu renta fija. |
| 🧭 **Score de riesgo** | `/riesgo`: score 0-100 con VaR y CVaR (histórico, normal y Monte Carlo), volatilidad GARCH, beta/alfa CAPM y tracking error vs S&P 500, Sharpe, inflación de México (Banxico) y escenarios de estrés. Se recalcula cada día y te avisa si cambia tu nivel. |
| 🎯 **Frontera eficiente** | `/frontera`: Markowitz con covarianza Ledoit-Wolf; tu portafolio vs mínima varianza y máximo Sharpe, y el mínimo CVaR posible. |
| 📅 **Calendario** | Te avisa la tarde anterior a que reporte resultados una de tus acciones. `/calendario`, `/dividendos`. |
| 🔔 **Alertas de precio** | `/alerta NVDA < 150`, `/alerta AAPL < 3500 MXN`, `/alerta NVDA -5%`. |
| 📰 **Noticias que mueven la bolsa** | Califica cada titular del 1 al 5 con Claude; solo avisa lo importante (máx. 3/hora). |
| 🗓 **Resúmenes** | Lunes 09:30 (arranque + agenda de la semana con búsqueda web) y viernes 16:00 (cierre + tu ganancia de la semana). Por Telegram, correo y HTML. |
| 💬 **Chat con Claude** | "¿Por qué cayó Banorte hoy?" (busca en internet), "avísame si Nvidia baja de 150", "¿cuánto gano en dividendos?". |
| 🩺 **Se cuida sola** | Te avisa si Yahoo, las noticias o la IA fallan, y te manda un respaldo de tus datos cada domingo. `/estado`. |
| 🔕 **No invasiva** | Horas silenciosas, `/silencio 60`, se esconde en pantalla completa, avisos agrupados. |

---

## 💬 Comandos

```
/menu                todo con botones, agrupado (💼 Mi dinero · 📈 Mercado · 🧭 Riesgo · 🔔 Alertas · ⚙️ Ajustes)
/ayuda               lo principal · /ayuda todo = todos los comandos por grupo
/portafolio          todas tus cuentas consolidadas (tarjeta) · /portafolio texto · /portafolio cuentas
/grafica 3m          rendimiento vs S&P 500 e IPC (1m, 3m, 6m, 1a)
/distribucion        pastel por sector + renta fija + efectivo
/rentafija           tu renta fija · /rentafija CETES 50000 10.5% 2027-03-15 · /quitarrentafija Nombre
/riesgo              score de riesgo 0-100 (tarjeta) · /riesgo detalle · /riesgo ya (recalcular)
/frontera            frontera eficiente de Markowitz
/hojaprecios         precios de la BMV con Google Finance (gratis) · comparar con Yahoo
/calendario          próximos resultados y dividendos
/dividendos          ingreso estimado por dividendos
/alerta NVDA < 150   alertas de precio  ·  /alertas  ·  /quitaralerta 3
/posicion VOO 2 480 USD   ·  /quitarposicion AAPL  ·  /cuentas  ·  /borrarcuenta Nombre
/noticias            resumen del día (lo importante + geopolítica, con links) · /noticias nuevo
/rendimiento         rendimiento real: TIR, vs S&P 500/IPC/CETES, por mes, dividendos, ventas e ISR
/aportacion · /retiro anotar depósitos/retiros a mano · /movimientos · /borrarmovimiento
/saldo               consumo de Claude y saldo estimado · /saldo 10 · /saldo aviso 3
/mercado             noticias que pueden mover la bolsa
/cotizar [símbolos]  ·  /animo
/lista  ·  /agregar AAPL WALMEX.MX  ·  /quitar AAPL
/resumen lunes | viernes
/silencio 60  ·  /avisos
/estado  ·  /respaldo  ·  /diagnostico  ·  /olvidar  ·  /ayuda
/esquina             (solo en la PC) regresa el orbe a su esquina
```

Símbolos de Yahoo Finance: EE.UU. tal cual (`AAPL`, `VOO`), BMV con `.MX` (`WALMEX.MX`, `GFNORTEO.MX`).

---

## 🖥 Instalar el orbe en tu PC (Windows)

```powershell
cd "C:\ruta\a\Bot_asistent"
python -m pip install -r requirements.txt
Copy-Item .env.example .env      # y llena ANTHROPIC_API_KEY
python main.py                   # o doble clic en Iniciar_Asistente.vbs
```

- **Solo**: sin `SERVER_URL`, el orbe hace todo el trabajo y te avisa en pantalla.
- **Conectado a tu servidor**: pon `SERVER_URL` y `API_TOKEN` (paso 7 de DEPLOY.md). El servidor hace
  el trabajo y el orbe muestra lo mismo, sin duplicar avisos.

Clic en el orbe = chat · clic derecho = menú · arrástralo a donde quieras.

---

## 📁 Estructura

```
Bot_asistent/
├── main.py              orbe de escritorio
├── server.py            servidor 24/7 + Telegram
├── actualizar.sh        actualizar el servidor con un zip nuevo
├── DEPLOY.md            guía VPS + Telegram
├── config/settings.py   lee el .env
├── core/
│   ├── ai_brain.py      Claude + herramientas + búsqueda web
│   ├── bot_core.py      núcleo compartido (comandos, tareas, avisos)
│   ├── remote_core.py   orbe conectado al servidor
│   ├── reminders.py     recordatorios
│   └── voice.py         voz (solo PC)
├── services/
│   ├── db.py                base SQLite (data/nova.db) y migración desde los JSON viejos
│   ├── motherduck.py        copia diaria de la base a MotherDuck (opcional)
│   ├── portfolio.py         cuentas, valuación en MXN/USD
│   ├── statement_parser.py  lee estados de cuenta con Claude
│   ├── history.py           historial diario y datos de rendimiento
│   ├── charts.py            tarjetas estilo app (/grafica, /distribucion, /riesgo, /frontera)
│   ├── risk.py              concentración, dólar y sectores
│   ├── risk_engine.py       score de riesgo: VaR/CVaR, GARCH, CAPM, Markowitz (numpy/scipy)
│   ├── ledger.py            bitácora de movimientos y cortes (SQLite, escritura incremental)
│   ├── ledger_query.py      /totales: sumas exactas con SQL (también herramienta de Claude)
│   ├── performance.py       TIR (XIRR), comparación justa, rendimiento por mes, ingresos, ISR
│   ├── ai_usage.py          consumo de Claude (tokens → USD) y aviso de saldo bajo
│   ├── news_digest.py       resumen nocturno de noticias (21:30) con links
│   ├── gfinance.py          precios BMV desde una hoja de Google (GOOGLEFINANCE)
│   ├── banxico.py           CETES 28 e inflación (INPC) de Banxico
│   ├── calendar_service.py  resultados y dividendos
│   ├── price_alerts.py      alertas de precio
│   ├── market_news.py       noticias calificadas 1-5
│   ├── market_data.py       precios (Yahoo)
│   ├── market_mood.py       color del orbe
│   ├── weekly_report.py     resúmenes lunes/viernes
│   ├── health.py            monitoreo y respaldos
│   ├── scheduler.py         tareas diarias
│   ├── telegram_bot.py      Telegram
│   ├── api_server.py        API privada servidor ↔ orbe
│   └── ...
├── ui/app_window.py     orbe, globos y chat
├── assets/fonts/        tipografía Inter (licencia SIL OFL)
├── data/                (se crea solo) nova.db con tus datos + cachés
└── reports/             (se crea solo) resúmenes, gráficas, respaldos
```

---

## 🧯 Problemas comunes

- **No salen precios**: `/diagnostico`. Yahoo a veces limita consultas; `yfinance` (ya incluido) sirve de respaldo.
- **El calendario o los dividendos dicen "necesito yfinance"**: `python -m pip install yfinance`.
- **"web search is not enabled"**: un administrador de tu organización la apagó en console.anthropic.com;
  Nova sigue funcionando sin ella (o pon `AI_WEB_SEARCH=false`).
- **No llegan los correos**: necesitas una *contraseña de aplicación* de Gmail, no tu contraseña normal.
- **"Invalid bearer token" / la IA no responde**: tu `ANTHROPIC_API_KEY` debe empezar con `sk-ant-api…`.
  Si empieza con `apikey_…` copiaste el *ID* de la clave: crea una nueva en console.anthropic.com → API Keys.
  `/estado` y `/diagnostico` te dicen si la clave se ve mal.

## 🔒 Seguridad

- El `.env` tiene tus claves: no lo compartas ni lo subas a GitHub.
- Tu bot de Telegram solo responde a los chats en `TELEGRAM_ALLOWED_CHAT_IDS`.
- Los estados de cuenta se envían a la API de Claude para leerlos y no se guardan; solo quedan las posiciones que confirmas.
