#!/usr/bin/env bash
# Actualiza Nova en el servidor con un zip nuevo, sin tocar tu .env ni tus datos.
# Uso:  bash /opt/nova/actualizar.sh /opt/Bot_asistent_v4.zip
set -euo pipefail
ZIP="${1:-}"
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -z "$ZIP" ] || [ ! -f "$ZIP" ]; then
  echo "Uso: bash $DIR/actualizar.sh /ruta/al/Bot_asistent_vX.zip"; exit 1
fi
command -v unzip >/dev/null || apt-get install -y unzip
BACKUP="/opt/nova-respaldo-$(date +%Y%m%d-%H%M)"
mkdir -p "$BACKUP"
cp -a "$DIR/.env" "$BACKUP/" 2>/dev/null || true
TMP="$(mktemp -d)"
unzip -q "$ZIP" -d "$TMP"
SRC="$TMP/Bot_asistent"
[ -d "$SRC" ] || SRC="$TMP"
# El zip no trae .env ni data/, así que no se pisan.
cp -a "$SRC/." "$DIR/"
rm -rf "$TMP"
cd "$DIR"
# Construye con Nova aún corriendo; luego lo detiene unos segundos para copiar data/
# (con la base SQLite cerrada, la copia queda 100% consistente).
docker compose build
docker compose stop
cp -a "$DIR/data" "$BACKUP/" 2>/dev/null || true
echo "Respaldo de .env y data/ en $BACKUP"
docker compose up -d
sleep 3
docker compose logs --tail 15
echo "✅ Nova actualizado."
