#!/usr/bin/env bash
set -Eeuo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Ejecuta: sudo ./actualizar_monitor.sh"
  exit 1
fi

APP_DIR="/opt/yollot-reactor"
APP_USER="${SUDO_USER:-pi}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AUTOSTART_DIR="/home/${APP_USER}/.config/autostart"

test -f "${APP_DIR}/.env" || {
  echo "No se encontró ${APP_DIR}/.env; primero instala yollot-reactor."
  exit 1
}

apt-get update
apt-get install -y python3-tk

install -d "${APP_DIR}/assets" "${APP_DIR}/deploy/autostart"
install -m 0644 "${SOURCE_DIR}/mqtt_db_bridge.py" "${APP_DIR}/mqtt_db_bridge.py"
install -m 0644 "${SOURCE_DIR}/monitor_yollot.py" "${APP_DIR}/monitor_yollot.py"
install -m 0644 "${SOURCE_DIR}/assets/atlcatli-yollot.png" "${APP_DIR}/assets/atlcatli-yollot.png"
install -m 0644 \
  "${SOURCE_DIR}/deploy/autostart/atlcatli-yollot-monitor.desktop.in" \
  "${APP_DIR}/deploy/autostart/atlcatli-yollot-monitor.desktop.in"

install -d -o "${APP_USER}" -g "${APP_USER}" "${AUTOSTART_DIR}"
sed -e "s|@@APP_DIR@@|${APP_DIR}|g" \
  "${SOURCE_DIR}/deploy/autostart/atlcatli-yollot-monitor.desktop.in" \
  > "${AUTOSTART_DIR}/atlcatli-yollot-monitor.desktop"
chown "${APP_USER}:${APP_USER}" "${AUTOSTART_DIR}/atlcatli-yollot-monitor.desktop"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"

"${APP_DIR}/.venv/bin/python" -m py_compile \
  "${APP_DIR}/mqtt_db_bridge.py" "${APP_DIR}/monitor_yollot.py"
systemctl restart yollotl-bridge
systemctl is-active --quiet yollotl-bridge

echo "Monitor instalado. Reinicia la Raspberry para comprobar el arranque automático."
