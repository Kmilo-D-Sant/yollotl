#!/usr/bin/env bash
set -Eeuo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Ejecuta: sudo ./install.sh"
  exit 1
fi

APP_DIR="/opt/yollot-reactor"
APP_USER="${SUDO_USER:-pi}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

apt-get update
apt-get install -y python3 python3-venv python3-dev python3-tk default-libmysqlclient-dev build-essential mariadb-server mosquitto mosquitto-clients

install -d -o "${APP_USER}" -g "${APP_USER}" "${APP_DIR}"
cp -a "${SOURCE_DIR}/." "${APP_DIR}/"
rm -rf "${APP_DIR}/.git" "${APP_DIR}/.venv"

if [[ ! -f "${APP_DIR}/.env" ]]; then
  cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
  DB_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  DJANGO_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
  HOST_IP="$(hostname -I | awk '{print $1}')"
  sed -i "s|CAMBIAR_ESTA_CLAVE|${DB_PASS}|" "${APP_DIR}/.env"
  sed -i "s|CAMBIAR_POR_UNA_CLAVE_LARGA_Y_ALEATORIA|${DJANGO_KEY}|" "${APP_DIR}/.env"
  sed -i "s|DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1|DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,${HOST_IP}|" "${APP_DIR}/.env"
fi

set -a
source "${APP_DIR}/.env"
set +a

python3 -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/pip" install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

systemctl enable --now mariadb mosquitto
mariadb <<SQL
CREATE DATABASE IF NOT EXISTS \`${DB_NAME}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '${DB_USER}'@'localhost' IDENTIFIED BY '${DB_PASSWORD}';
ALTER USER '${DB_USER}'@'localhost' IDENTIFIED BY '${DB_PASSWORD}';
GRANT ALL PRIVILEGES ON \`${DB_NAME}\`.* TO '${DB_USER}'@'localhost';
FLUSH PRIVILEGES;
SQL

chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
chmod 600 "${APP_DIR}/.env"
usermod -aG dialout "${APP_USER}"

runuser -u "${APP_USER}" -- env $(grep -v '^#' "${APP_DIR}/.env" | xargs) "${APP_DIR}/.venv/bin/python" "${APP_DIR}/manage.py" migrate
runuser -u "${APP_USER}" -- env $(grep -v '^#' "${APP_DIR}/.env" | xargs) "${APP_DIR}/.venv/bin/python" "${APP_DIR}/manage.py" check --deploy

sed -e "s|@@APP_USER@@|${APP_USER}|g" -e "s|@@APP_DIR@@|${APP_DIR}|g" "${APP_DIR}/deploy/systemd/yollotl-web.service.in" > /etc/systemd/system/yollotl-web.service
sed -e "s|@@APP_USER@@|${APP_USER}|g" -e "s|@@APP_DIR@@|${APP_DIR}|g" "${APP_DIR}/deploy/systemd/yollotl-bridge.service.in" > /etc/systemd/system/yollotl-bridge.service

systemctl daemon-reload
systemctl enable --now yollotl-web yollotl-bridge

# Monitor gráfico: se abre al iniciar la sesión del escritorio de Raspberry Pi.
AUTOSTART_DIR="/home/${APP_USER}/.config/autostart"
install -d -o "${APP_USER}" -g "${APP_USER}" "${AUTOSTART_DIR}"
sed -e "s|@@APP_DIR@@|${APP_DIR}|g" \
  "${APP_DIR}/deploy/autostart/atlcatli-yollot-monitor.desktop.in" \
  > "${AUTOSTART_DIR}/atlcatli-yollot-monitor.desktop"
chown "${APP_USER}:${APP_USER}" "${AUTOSTART_DIR}/atlcatli-yollot-monitor.desktop"

IP_ADDR="$(hostname -I | awk '{print $1}')"
echo "Instalación terminada. Abre: http://${IP_ADDR:-localhost}:${WEB_PORT:-8000}"
echo "Si cambias .env: sudo systemctl restart yollotl-web yollotl-bridge"
