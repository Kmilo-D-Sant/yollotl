# Yollot Reactor IA — control de medio puente

Paquete compacto para Raspberry Pi que reúne:

- panel de control web en Django;
- enlace serie ESP32 ↔ MQTT ↔ MariaDB;
- control Modbus RTU de una tarjeta de relevadores mediante un FTDI USB-RS485;
- firmware del ESP32;
- arranque automático mediante `systemd`.
- monitor gráfico local AtlCalTli-yollot, iniciado con la sesión del escritorio.

## Instalación desde GitHub

En Raspberry Pi OS o Debian:

```bash
git clone https://github.com/AurelioGuarneros/yollot-reactor.git
cd yollot-reactor
sudo ./install.sh
```

El instalador crea `/opt/yollot-reactor`, instala MariaDB y Mosquitto, prepara Python, crea la base de datos, ejecuta migraciones y activa los servicios.

Al terminar muestra la dirección del panel, normalmente:

```text
http://IP_DE_LA_RASPBERRY:8000
```

## Antes de conectar potencia

Esta aplicación controla electrónica de potencia. Verifica primero, sin tensión en el bus, el puerto serie, las salidas del ESP32, el relevador, la precarga, el paro físico y el límite `MAX_DUTY`.

## Configuración

La configuración queda en `/opt/yollot-reactor/.env`. Para detectar el ESP32:

```bash
ls -l /dev/serial/by-id/
```

Mapa RS485 del remolque:

- dirección 1: medidor de potencia Rish Delta Energy NX;
- dirección 2: CH1 contactor de trabajo, CH2 carga de capacitores, CH3 abrir
  válvula, CH4 cerrar válvula, CH5 bomba prefiltro, CH6 bomba para llenar el
  DAF, CH7 llenar el reactor y CH8 UV;
- dirección 3: CH1 auxiliar, CH2 encender ozono y CH3 bomba de salida de lodos.

La válvula se acciona con pulsos independientes de apertura y cierre (CH3/CH4),
con PARAR desde el panel. La bomba se conmuta mediante el contacto del relevador
para accionar el contactor/protección dimensionados para el motor; no conectar
el motor directamente al relevador sin verificar la corriente de arranque y la
capacidad de contacto. El sensor AJ-SR04M se lee en TRIG GPIO18 y ECHO GPIO19.

El firmware de los módulos usa `0x0100` para ON y `0x0200` para OFF. El comando
`SAFE_OFF` detiene el PWM e intenta apagar las salidas controladas por RS485. Es
un respaldo de software y no sustituye el paro de emergencia cableado.

La pantalla inicia en 10000 Hz, muestra el tiempo de reacción y guarda inicio,
fin, duración, frecuencia, duty y motivo de finalización en el historial.

En la instalación del remolque, ajustar `.env` a `RS485_METER_ADDRESS=1`, `RS485_ADDRESS=2` y `RS485_OZONE_ADDRESS=3` antes de reiniciar servicios; no basta con cambiar `.env.example`. El ECHO del sensor no debe exceder 3.3 V en GPIO19; verificar la salida del AJ-SR04M y usar divisor de tensión si entrega 5 V.

El medidor se consulta por FC04 y publica V12/V23/V31, I1/I2/I3, potencia total,
frecuencia y energía importada acumulada. El panel permite iniciar y terminar
conteos de consumo en kWh y guarda los intervalos en MariaDB. Conviene usar el
puerto estable del ESP32 como `SERIAL_PORT` y el adaptador RS485 como
`RS485_PORT`. Después de cualquier cambio:

```bash
sudo systemctl restart yollotl-web yollotl-bridge
```

Diagnóstico:

```bash
systemctl status yollotl-web yollotl-bridge --no-pager
journalctl -u yollotl-bridge -n 100 --no-pager
```

El monitor local muestra órdenes, confirmaciones RS485, errores, tráfico del
ESP32 y el estado del apagado seguro. Es únicamente de supervisión: cerrarlo no
detiene los servicios ni sustituye el paro físico. Se inicia desde
`~/.config/autostart/atlcatli-yollot-monitor.desktop`.

## Firmware

Abrir `firmware/esp32/ESP32_version5_2.ino` en Arduino IDE y cargarlo al ESP32.
Esta versión usa GPIO32 (HIN/PWM A) y GPIO33 (LIN/PWM B); el nivel queda en
GPIO18/19. Se comunica a 115200 baudios.

## Estructura

```text
control/              aplicación Django
medio_puente/         configuración del servidor
firmware/esp32/       programa del ESP32
deploy/systemd/       servicios de arranque automático
mqtt_db_bridge.py     puente de control y mediciones
install.sh            instalador para Raspberry Pi
```

## Pendientes funcionales detectados

El panel mantiene separados el puerto serie del ESP32 y el puerto FTDI-RS485 de
las salidas. Antes de energizar potencia verifica manualmente la secuencia de
precarga, los enclavamientos y el paro de emergencia físico.
