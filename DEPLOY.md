# 🚀 Nova en un servidor + Telegram — guía paso a paso

Al terminar tendrás:

- **Nova corriendo 24/7 en un VPS**, aunque tu PC esté apagada.
- **Alertas de bolsa, resúmenes del lunes/viernes y recordatorios en Telegram** (en tu celular).
- Chat con Nova desde Telegram: comandos (`/lista`, `/cotizar`…) o escribiéndole normal.
- (Opcional) **El orbe de tu PC conectado al servidor**, mostrando lo mismo sin duplicar avisos.

Tiempo: ~30–40 minutos la primera vez.

---

## 1. Crea tu bot de Telegram (2 min)

1. En Telegram busca **@BotFather** y escríbele `/newbot`.
2. Ponle un nombre (ej. `Nova`) y un usuario que termine en `bot` (ej. `nova_ian_bot`).
3. Te dará un **token** como `7412345678:AAE...`. Guárdalo; es la llave de tu bot.
4. (Opcional) `/setuserpic` para ponerle foto.

> Tu bot solo le responderá a tu chat. Si alguien más lo encuentra, solo recibe un "este bot es privado".

---

## 2. Contrata un VPS básico

Con **1 GB de RAM** sobra. Elige **Ubuntu 24.04** y la región que quieras (latencia no importa).

| Proveedor | Plan sugerido | Notas |
|---|---|---|
| Vultr | Cloud Compute 1 GB | Fácil, muchas regiones en Norteamérica |
| DigitalOcean | Basic Droplet 1 GB | Muy buena documentación |
| Hetzner | CX23 / CAX11 | Más RAM por el precio; regiones en EE.UU. y Europa |

Al crearlo, en "SSH keys" agrega tu llave (o usa contraseña). Anota la **IP pública**.

Para crear una llave SSH en Windows (PowerShell): `ssh-keygen` → Enter a todo → copia el contenido de
`C:\Users\TU_USUARIO\.ssh\id_ed25519.pub` en el panel del proveedor.

---

## 3. Entra al servidor e instala Docker

En PowerShell de tu PC:

```powershell
ssh root@IP_DE_TU_SERVIDOR
```

Ya dentro del servidor:

```bash
# Actualiza e instala Docker
apt update && apt upgrade -y
curl -fsSL https://get.docker.com | sh

# Firewall: solo SSH abierto
ufw allow OpenSSH
ufw --force enable

# Parches de seguridad automáticos
apt install -y unattended-upgrades

# Memoria de respaldo (swap) de 1 GB: evita que el servidor se quede corto
# al construir la imagen de Docker. Solo se hace una vez.
fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
```

---

## 4. Sube el proyecto

En **PowerShell de tu PC**, desde la carpeta que contiene `Bot_asistent`:

```powershell
tar -czf nova.tgz --exclude=.venv --exclude=__pycache__ --exclude=.env Bot_asistent
scp nova.tgz root@IP_DE_TU_SERVIDOR:/opt/
```

En el **servidor**:

```bash
cd /opt && tar -xzf nova.tgz && mv Bot_asistent nova && cd nova
```

Si ya tenías tu lista de acciones en la PC, súbela también (desde PowerShell):

```powershell
scp Bot_asistent\data\watchlist.json root@IP_DE_TU_SERVIDOR:/opt/nova/data/
```

---

## 5. Configura el `.env` del servidor

```bash
cp .env.example .env
nano .env
```

Llena como mínimo:

```ini
ANTHROPIC_API_KEY=sk-ant-...          # tu clave de Claude
TELEGRAM_BOT_TOKEN=7412345678:AAE...  # el token de BotFather
TELEGRAM_ALLOWED_CHAT_IDS=            # déjalo vacío por ahora (paso 6)
TZ=America/Mexico_City
WATCHLIST=AAPL,NVDA,WALMEX.MX         # solo si no subiste tu watchlist.json

# Opcional: también recibir los resúmenes por correo
EMAIL_ADDRESS=tucorreo@gmail.com
EMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
REPORT_BY_EMAIL=true
```

Guarda con `Ctrl+O`, Enter, `Ctrl+X`.

---

## 6. Arranca y vincula tu Telegram

```bash
docker compose up -d --build
docker compose logs -f        # Ctrl+C para salir de los logs (Nova sigue corriendo)
```

1. En Telegram abre tu bot y escríbele `hola`.
2. Te responderá **"Tu chat ID es: 123456789"**.
3. Ponlo en el `.env`: `TELEGRAM_ALLOWED_CHAT_IDS=123456789` y reinicia:

```bash
nano .env
docker compose up -d --force-recreate
```

Te llegará **"🟢 Nova en línea en el servidor."** Prueba:

```
/diagnostico
/agregar AAPL WALMEX.MX
/cotizar
/estado
/resumen viernes
```

Las alertas traen botones **👍 Útil / 👎 No me sirve**: se guardan en `data/feedback.jsonl`
para afinar el filtro más adelante. En horas silenciosas (`QUIET_HOURS`) o con `/silencio 60`
los mensajes **llegan igual pero sin sonido**.

---

## 7. (Opcional) Conecta el orbe de tu PC al servidor

Así el orbe muestra las mismas alertas y el ánimo del mercado, y tus comandos del chat del orbe
van al servidor (una sola lista de acciones). Usaremos **Tailscale**, una red privada gratis:
el puerto **no** queda abierto a internet.

1. **Servidor:**
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   tailscale up            # abre el enlace que te da e inicia sesión
   tailscale ip -4         # anota esta IP, ej. 100.101.102.103
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # copia el resultado
   ```
   En `/opt/nova/.env`:
   ```ini
   API_TOKEN=el_texto_largo_que_generaste
   API_PUBLISH_IP=100.101.102.103
   ```
   `docker compose up -d --force-recreate`

2. **PC:** instala Tailscale para Windows (tailscale.com/download) con la misma cuenta.
   En el `.env` de tu PC:
   ```ini
   SERVER_URL=http://100.101.102.103:8787
   API_TOKEN=el_mismo_texto_largo
   ```
   Reinicia el orbe. Verás "Conectado a tu servidor" en el chat.

En modo conectado la PC **no** revisa noticias ni hace resúmenes (lo hace el servidor), así no se duplican.
La voz y los recordatorios siguen funcionando en tu PC. `/grafica` te llega a Telegram.

---

## 8. Mantenimiento

| Qué | Comando (en `/opt/nova`) |
|---|---|
| Ver logs | `docker compose logs -f --tail 100` |
| Reiniciar | `docker compose restart` |
| Detener | `docker compose down` |
| Actualizar a una versión nueva | sube el zip a `/opt/` y corre `bash /opt/nova/actualizar.sh /opt/Bot_asistent_vX.zip` (respalda `.env` y `data/`, no los pisa) |
| Respaldar | `/respaldo` en Telegram (zip con una copia consistente de `data/nova.db`) o copia `data/` con Nova detenido |
| Consultar la base | `docker compose exec nova python -c "import sqlite3;c=sqlite3.connect('data/nova.db');print(c.execute('select count(*) from movements').fetchone())"` |

Nova se reinicia solo si se cae o si el servidor se reinicia (`restart: unless-stopped`).

---

## 💼 Cargar tu portafolio desde el estado de cuenta

Mándale a tu bot de Telegram tu estado de cuenta como **archivo** (PDF, captura o Excel). Sirve para
acciones (GBM, Revolut, IBKR…) y para **renta fija** (CETESdirecto, pagarés, fondos de deuda, cajitas de
Nu/Mercado Pago…). La renta fija entra en `/portafolio` y en el pastel de `/distribucion`.
Nova lo lee con Claude, te muestra lo que encontró y lo guarda solo si tocas **✅ Guardar**.

- Cada cuenta se sigue **en su moneda**: GBM en pesos, Revolut/IBKR/Schwab en dólares.
  Si un estado trae una parte en pesos y otra en dólares, se separan en dos cuentas.
- Si el PDF tiene contraseña, escribe en el comentario del archivo: `clave TU_CONTRASEÑA`.
- Mandar el estado de un mes nuevo **reemplaza** las posiciones de esa cuenta.
- El archivo no se guarda; solo las posiciones (en `data/portfolio.json`). Se envía a la API de
  Claude para leerlo.
- Comandos: `/portafolio`, `/distribucion`, `/rentafija`, `/rentafija CETES 50000 10.5% 2027-03-15`,
  `/posicion VOO 2 480 USD`, `/quitarposicion AAPL`, `/quitarrentafija Nombre`, `/cuentas`, `/borrarcuenta Nombre`.

---

## 🟢 Precios de la BMV con Google Finance (gratis)

Yahoo a veces trae precios viejos o raros para emisoras mexicanas (sobre todo FIBRAs). Nova puede
tomar el precio de esas acciones (.MX) de Google Finance, a través de una hoja de Google publicada:

1. En Telegram: `/hojaprecios` → Nova te manda `precios_nova.csv` con tus emisoras de la BMV.
2. En tu compu abre `sheets.new` → Archivo → Configuración → Configuración regional: **México**.
3. Archivo → Importar → Subir `precios_nova.csv` → **Reemplazar hoja actual**.
4. Revisa que `price`, `closeyest` y `changepct` tengan números. `#N/A` = corrige el símbolo en la
   columna `google` (formato `BMV:FUNO11`; NAFTRAC es `BMV:NAFTRACISHRS`). `#ERROR!` = Ctrl+H,
   reemplaza `,` por `;` marcando «Buscar también en fórmulas».
5. Archivo → Compartir → **Publicar en la web** → la hoja → **Valores separados por comas (.csv)** →
   Publicar → copia el link.
6. En Telegram: `/hojaprecios EL_LINK`. Con `/hojaprecios` ves Google vs Yahoo lado a lado.

Cuando compres una emisora nueva: `/hojaprecios plantilla` y vuelve a importarla en la misma hoja
(el link no cambia). Yahoo se sigue usando para EE.UU., el S&P 500 y el historial de las gráficas.
Para apagarlo: `/hojaprecios quitar`.

---

## 🧭 Score de riesgo y token de Banxico (v8)

`/riesgo` usa la tasa de **CETES 28** como tasa libre de riesgo y la **inflación (INPC)** de México,
ambas directo de Banxico. El token es gratis:

1. Entra a https://www.banxico.org.mx/SieAPIRest/service/v1/token
2. Acepta los términos, resuelve el captcha y copia el token (64 caracteres).
3. En el servidor: `nano /opt/nova/.env` y agrega la línea `BANXICO_TOKEN=tu_token`.
4. Reinicia: `cd /opt/nova && docker compose up -d --force-recreate`
5. Prueba en Telegram: `/diagnostico` debe decir `✓ Banxico: CETES 28 = …%`.

Sin token todo funciona: usa la tasa de tu renta fija como libre de riesgo y omite la inflación.
El cálculo tarda ~1–5 s en el VPS (1 vCPU) y usa ~60 MB de RAM; se guarda en `data/risk_cache.json`
y se repite solo cada día hábil a las `RISK_TIME` (16:15).

---

## 🗄 Base de datos SQLite y copia a MotherDuck (v9.1)

Desde la v9.1 Nova guarda todo en **un solo archivo**: `data/nova.db` (SQLite, modo WAL).

**La primera vez que arranca la v9.1** migra sola tus archivos viejos (`portfolio.json`, `ledger.json`,
`history.csv`, alertas, lista, consumo de Claude, noticias y votos):

1. Hace un zip de todo en `data/legacy_json/respaldo_antes_de_sqlite_….zip`.
2. Copia cada archivo a la base y **comprueba que los conteos cuadren**.
3. Solo entonces mueve el archivo viejo a `data/legacy_json/` (no se borra nada).

En los logs verás líneas como `[DB] Portafolio: 12 registro(s) migrados de portfolio.json`.
Si algo no cuadra, deja el JSON en su lugar y lo dice en el log. Los cachés (riesgo, calendario,
Banxico, hoja de Google) siguen como archivos porque se regeneran solos.

**Copia diaria a MotherDuck (opcional)** — para consultar tus datos con SQL desde la web:

1. En https://app.motherduck.com → *Settings* → *Access tokens* crea un token (lectura/escritura).
2. `nano /opt/nova/.env` y agrega `MOTHERDUCK_TOKEN=tu_token` (opcional `MOTHERDUCK_DB=nova`).
3. `cd /opt/nova && docker compose up -d --force-recreate`
4. En Telegram: `/sincronizar` → «✓ Copiado a MotherDuck…». Después se repite sola cada noche a las
   `MOTHERDUCK_SYNC_TIME` (23:15).

Nova crea (si no existe) la base `nova` y reemplaza sus tablas con la foto del día; **no lee ni toca tus
otras bases**. Las fechas llegan como `DATE`/`TIMESTAMP` y hay una tabla `_sync_log` con cada copia.
Gasta unos segundos de cómputo al día y unos pocos MB de almacenamiento. Si MotherDuck falla, Nova sigue
igual (todo vive en `nova.db`) y te avisa por Telegram.

**Sumas exactas (v9.2):** `/totales dividendos FUNO 2026`, `/totales ingresos 12m por=mes`,
`/totales comisiones 2026 por=tipo`. La base hace la suma; también Claude la usa cuando preguntas
"¿cuánto me pagó…?", en vez de leer todo `/rendimiento`.

---

## 💰 Costos aproximados

- **VPS:** ~5–6 USD/mes (≈ 90–120 MXN). Revisa el precio final en el panel del proveedor.
- **Claude:** chat + calificar noticias + 2 resúmenes por semana. Revisa tu consumo en
  console.anthropic.com los primeros días; para gastar menos sube `MARKET_NEWS_INTERVAL`
  o pon `MARKET_NEWS_USE_AI=false`.
- **Telegram y Tailscale:** gratis.

## 🔒 Seguridad

- El `.env` del servidor tiene tus claves: no lo compartas ni lo subas a GitHub.
- Solo el puerto SSH queda abierto; la API vive dentro de Tailscale.
- Si el token del bot se filtra: en @BotFather → `/revoke` y pon el nuevo en el `.env`.
