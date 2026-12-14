import json
import time
import threading
import struct
from datetime import datetime

import serial
import pymysql
import paho.mqtt.client as mqtt
import os


# =========================
# CONFIGURACIÓN SERIAL
# =========================

SERIAL_PORT = os.environ.get("SERIAL_PORT", "/dev/ttyACM0")
BAUD = int(os.environ.get("SERIAL_BAUD", "115200"))
RS485_PORT = os.environ.get(
    "RS485_PORT",
    "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_BG043HZ7-if00-port0",
)
RS485_BAUD = int(os.environ.get("RS485_BAUD", "9600"))
RS485_METER_ADDRESS = int(os.environ.get("RS485_METER_ADDRESS", "1"))
RS485_ADDRESS = int(os.environ.get("RS485_ADDRESS", "2"))
RS485_OZONE_ADDRESS = int(os.environ.get("RS485_OZONE_ADDRESS", "3"))
RS485_METER_INTERVAL = float(os.environ.get("RS485_METER_INTERVAL", "5"))

# La dirección 1 es el medidor. La tarjeta en dirección 2 controla el remolque;
# CH3/CH4 son las dos direcciones de la válvula y se accionan enclavadas.
# La tarjeta en dirección 3 conserva las salidas auxiliares.
SALIDAS_RS485 = {
    (RS485_ADDRESS, 1): "contactor_trabajo",
    (RS485_ADDRESS, 2): "carga_capacitores",
    (RS485_ADDRESS, 3): "valvula_abrir",
    (RS485_ADDRESS, 4): "valvula_cerrar",
    (RS485_ADDRESS, 5): "bomba_prefiltro",
    (RS485_ADDRESS, 6): "suministrar_agua_daf",
    (RS485_ADDRESS, 7): "llenar_reactor",
    (RS485_ADDRESS, 8): "uv",
    (RS485_OZONE_ADDRESS, 1): "auxiliar",
    (RS485_OZONE_ADDRESS, 2): "encender_ozono",
    (RS485_OZONE_ADDRESS, 3): "bomba_salida_lodos",
}


# =========================
# CONFIGURACIÓN MQTT
# =========================

MQTT_BROKER = os.environ.get("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))

TOPIC_CMD = "reactor/control/cmd"
TOPIC_STATUS = "reactor/control/status"
TOPIC_MEAS = "reactor/medicion/status"
TOPIC_MONITOR = "reactor/monitor/eventos"
TOPIC_POWER = "reactor/potencia/status"
TOPIC_LEVEL = "reactor/nivel/status"


# =========================
# CONFIGURACIÓN MARIADB
# =========================

DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_USER = os.environ.get("DB_USER", "pi_control")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
DB_NAME = os.environ.get("DB_NAME", "control_relevadores")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
MAX_DUTY = float(os.environ.get("MAX_DUTY", "80"))
FREQ_MIN_HZ = int(os.environ.get("FREQ_MIN_HZ", "1000"))
FREQ_MAX_HZ = int(os.environ.get("FREQ_MAX_HZ", "20000"))


serial_lock = threading.Lock()
rs485_lock = threading.RLock()
arduino = None
mqtt_client = None


def crc16_modbus(datos):
    crc = 0xFFFF
    for byte in datos:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def trama_modbus(datos):
    return datos + crc16_modbus(datos).to_bytes(2, "little")


def validar_crc_modbus(respuesta):
    if len(respuesta) < 4:
        return False
    esperado = int.from_bytes(respuesta[-2:], "little")
    return crc16_modbus(respuesta[:-2]) == esperado


def intercambio_rs485(datos, longitud_respuesta):
    trama = trama_modbus(datos)

    with rs485_lock:
        with serial.Serial(
            RS485_PORT,
            RS485_BAUD,
            bytesize=8,
            parity="N",
            stopbits=1,
            timeout=0.7,
        ) as bus:
            bus.reset_input_buffer()
            bus.write(trama)
            bus.flush()
            time.sleep(0.10)
            respuesta = bus.read(longitud_respuesta)

    if not respuesta:
        raise RuntimeError("la tarjeta RS485 no respondió")
    if not validar_crc_modbus(respuesta):
        raise RuntimeError(f"CRC RS485 inválido: {respuesta.hex(' ')}")
    return trama, respuesta


def leer_salida_rs485(direccion, canal):
    if (direccion, canal) not in SALIDAS_RS485:
        raise ValueError("canal RS485 fuera de rango")

    datos = bytes([direccion, 0x03, 0x00, canal, 0x00, 0x01])
    _, respuesta = intercambio_rs485(datos, 7)
    if respuesta[:3] != bytes([direccion, 0x03, 0x02]):
        raise RuntimeError(f"respuesta RS485 inesperada: {respuesta.hex(' ')}")
    return int.from_bytes(respuesta[3:5], "big")


def controlar_salida_rs485(direccion, canal, encender):
    if (direccion, canal) not in SALIDAS_RS485:
        raise ValueError("canal RS485 fuera de rango")

    # Firmware OKY3015-13: 0x0100=ON y 0x0200=OFF.
    orden = 0x01 if encender else 0x02
    datos = bytes([direccion, 0x06, 0x00, canal, orden, 0x00])
    enviado, respuesta = intercambio_rs485(datos, 8)
    if respuesta != enviado:
        raise RuntimeError(f"eco RS485 inesperado: {respuesta.hex(' ')}")
    # El módulo confirma la orden con el eco FC06. El probador validado usa
    # esta misma confirmación; no exigimos una lectura FC03 adicional.
    return 1 if encender else 0


def controlar_valvula_direccional(direccion):
    """Acciona CH3 abrir y CH4 cerrar, sin energizar ambos sentidos juntos."""
    if direccion == "OPEN":
        secuencia = [(4, False), (3, True)]
    elif direccion == "CLOSE":
        secuencia = [(3, False), (4, True)]
    elif direccion == "STOP":
        secuencia = [(3, False), (4, False)]
    else:
        raise ValueError("Dirección de válvula inválida")

    confirmaciones = []
    with rs485_lock:
        for canal, encender in secuencia:
            controlar_salida_rs485(RS485_ADDRESS, canal, encender)
            confirmaciones.append((canal, encender))
            estado = "ON" if encender else "OFF"
            nombre = SALIDAS_RS485[(RS485_ADDRESS, canal)]
            guardar_evento(
                evento=f"OUTPUT_{estado}",
                comando=f"MOD{RS485_ADDRESS} CH{canal} {estado} (VALVE_{direccion})",
                relay=estado,
                mensaje=f"MOD{RS485_ADDRESS} CH{canal} {nombre}: eco RS485 confirmado",
                payload={"address": RS485_ADDRESS, "channel": canal, "state": estado},
            )
    return confirmaciones




def leer_medidor_potencia():
    """Lee Rish Delta Energy NX por Modbus RTU (FC04, valores IEEE754)."""
    def leer_float(offset, cantidad):
        datos = bytes([RS485_METER_ADDRESS, 0x04]) + struct.pack(">HH", offset, cantidad)
        _, respuesta = intercambio_rs485(datos, 5 + cantidad * 2)
        if respuesta[0] != RS485_METER_ADDRESS:
            raise RuntimeError(f"dirección inesperada del medidor: {respuesta.hex(' ')}")
        if respuesta[1] & 0x80:
            raise RuntimeError(f"excepción Modbus del medidor: {respuesta.hex(' ')}")
        if respuesta[1] != 0x04 or respuesta[2] != cantidad * 2:
            raise RuntimeError(f"respuesta inesperada del medidor: {respuesta.hex(' ')}")
        return [struct.unpack(">f", respuesta[3+i*4:7+i*4])[0]
                for i in range(cantidad // 2)]

    valores = leer_float(0, 12)
    voltajes_linea_linea = leer_float(200, 6)  # 30201/30203/30205: V12, V23, V31
    watt_hz = leer_float(52, 2) + leer_float(70, 2)
    # Rish Delta Energy NX: 30073 (offset 72) = energía activa importada en Wh.
    energia_importacion_wh = leer_float(72, 2)[0]
    return {
        "ok": True,
        "direccion": RS485_METER_ADDRESS,
        "V1": valores[0], "V2": valores[1], "V3": valores[2],
        "I1": valores[3], "I2": valores[4], "I3": valores[5],
        "V12": voltajes_linea_linea[0],
        "V23": voltajes_linea_linea[1],
        "V31": voltajes_linea_linea[2],
        "W_total": watt_hz[0], "frecuencia_hz": watt_hz[1],
        "energia_importacion_Wh": energia_importacion_wh,
        "energia_importacion_kWh": energia_importacion_wh / 1000.0,
        "timestamp": time.time(),
    }


def leer_medidor_loop():
    """Consulta periódicamente el medidor sin bloquear el bridge MQTT/ESP32."""
    while True:
        try:
            data = leer_medidor_potencia()
            mensaje = json.dumps(data, ensure_ascii=False)
            if mqtt_client is not None:
                mqtt_client.publish(TOPIC_POWER, mensaje, qos=0, retain=True)
            guardar_evento(
                evento="MEDICION_POTENCIA",
                mensaje=f"Medidor trifásico: {data['W_total']:.1f} W",
                payload=data,
            )
            print(f"[MEDIDOR] {mensaje}", flush=True)
        except Exception as e:
            error = {"ok": False, "error": str(e), "timestamp": time.time()}
            if mqtt_client is not None:
                mqtt_client.publish(TOPIC_POWER, json.dumps(error), qos=0, retain=True)
            guardar_evento(
                evento="MEDICION_POTENCIA",
                mensaje=f"Error de lectura del medidor: {e}",
                payload=error,
            )
            print(f"[MEDIDOR ERROR] {e}", flush=True)
        time.sleep(max(1.0, RS485_METER_INTERVAL))


def abrir_serial():
    global arduino

    nuevo_puerto = serial.Serial(SERIAL_PORT, BAUD, timeout=1)
    time.sleep(2)

    with serial_lock:
        anterior = arduino
        arduino = nuevo_puerto

    if anterior is not None:
        try:
            anterior.close()
        except Exception:
            pass

    print(f"[SERIAL] Conectado: {SERIAL_PORT}", flush=True)


def conectar_db():
    return pymysql.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        port=DB_PORT,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


def guardar_evento(evento, comando=None, duty=None, pwm=None, relay=None, mensaje=None, payload=None):
    try:
        conn = conectar_db()

        with conn.cursor() as cur:
            sql = """
                INSERT INTO medio_puente_eventos
                (Fecha, Origen, Evento, Comando, Duty, PwmEstado, RelayEstado, Mensaje, PayloadJson)
                VALUES
                (NOW(), %s, %s, %s, %s, %s, %s, %s, %s)
            """

            cur.execute(sql, (
                "raspberry_bridge",
                evento,
                comando,
                duty,
                pwm,
                relay,
                mensaje,
                json.dumps(payload, ensure_ascii=False) if payload else None,
            ))

        conn.close()

    except Exception as e:
        print(f"[DB ERROR evento] {e}")


def guardar_medicion(data):
    try:
        conn = conectar_db()

        alarma = data.get("ALARM")

        if alarma == "NONE":
            alarma = None

        with conn.cursor() as cur:
            sql = """
                INSERT INTO medio_puente_mediciones
                (
                    Fecha,
                    Sensor,
                    CorrienteA,
                    DeltaA,
                    VoltajeSensorV,
                    AdcRaw,
                    AdcCero,
                    DutyActual,
                    DutyObjetivo,
                    PwmEstado,
                    RelayEstado,
                    Alarma,
                    PayloadJson
                )
                VALUES
                (
                    NOW(),
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s,
                    %s
                )
            """

            cur.execute(sql, (
                "HW-525/ACS758",
                data.get("I"),
                data.get("DELTA"),
                data.get("V"),
                data.get("ADC"),
                data.get("ADC0"),
                data.get("DUTY"),
                data.get("DUTYOBJ"),
                data.get("PWM"),
                data.get("RELAY"),
                alarma,
                json.dumps(data, ensure_ascii=False),
            ))

            medicion_id = cur.lastrowid

        conn.close()
        return medicion_id

    except Exception as e:
        print(f"[DB ERROR medición] {e}")
        return None


def publicar_estado(texto):
    payload = {
        "origen": "raspberry_bridge",
        "mensaje": texto,
        "timestamp": time.time(),
    }

    mqtt_client.publish(
        TOPIC_STATUS,
        json.dumps(payload, ensure_ascii=False),
        qos=0,
        retain=False,
    )


def publicar_monitor(tipo, mensaje, **campos):
    """Publica un evento estructurado para la ventana local de supervisión."""
    payload = {
        "fecha": datetime.now().isoformat(timespec="seconds"),
        "tipo": tipo,
        "mensaje": mensaje,
        **campos,
    }
    mqtt_client.publish(
        TOPIC_MONITOR,
        json.dumps(payload, ensure_ascii=False),
        qos=0,
        retain=False,
    )


def publicar_medicion(data, medicion_id=None):
    payload = {
        "id": medicion_id,
        "fecha": datetime.now().isoformat(),
        "sensor": "HW-525/ACS758",
        "corriente_a": data.get("I"),
        "delta_a": data.get("DELTA"),
        "voltaje_sensor_v": data.get("V"),
        "adc_raw": data.get("ADC"),
        "adc_cero": data.get("ADC0"),
        "duty_actual": data.get("DUTY"),
        "duty_objetivo": data.get("DUTYOBJ"),
        "pwm_estado": data.get("PWM"),
        "relay_estado": data.get("RELAY"),
        "alarma": None if data.get("ALARM") == "NONE" else data.get("ALARM"),
    }

    mqtt_client.publish(
        TOPIC_MEAS,
        json.dumps(payload, ensure_ascii=False),
        qos=0,
        retain=True,
    )


def enviar_a_arduino(comando):
    comando = comando.strip()

    if not comando:
        return

    with serial_lock:
        if arduino is None or not arduino.is_open:
            raise RuntimeError("ESP32 no conectado al puerto serial")
        arduino.write((comando + "\n").encode("utf-8"))

    print(f"[SERIAL -> ARDUINO] {comando}")
    publicar_monitor(
        "ESP32_TX", f"Orden enviada al ESP32: {comando}", orden=comando
    )


def parsear_medicion(linea):
    # Acepta tanto DIST_CM=20.4 como DIST_CM = 20.4, según el firmware
    # o el formato que entregue el monitor serial.
    linea_normalizada = linea.replace(" = ", "=").replace(" =", "=").replace("= ", "=")
    partes = linea_normalizada.split()

    data = {
        "raw": linea,
        "timestamp": time.time(),
    }

    for parte in partes[1:]:
        if "=" in parte:
            clave, valor = parte.split("=", 1)

            try:
                if "." in valor or "-" in valor:
                    data[clave] = float(valor)
                else:
                    data[clave] = int(valor)
            except ValueError:
                data[clave] = valor

    return data


def procesar_json(payload_texto):
    try:
        data = json.loads(payload_texto)
    except json.JSONDecodeError:
        publicar_estado("ERROR: JSON inválido")
        guardar_evento(
            evento="ERROR_JSON",
            mensaje="JSON inválido",
            payload={"raw": payload_texto}
        )
        return

    cmd = str(data.get("cmd", "")).upper().strip()
    publicar_monitor(
        "ORDEN_RECIBIDA",
        f"Orden recibida: {cmd or '(vacía)'}",
        orden=cmd,
        detalle=data,
    )

    if cmd in ["SET_FREQ", "FREQ", "FREQUENCY"]:
        try:
            freq = int(float(data.get("freq", data.get("frecuencia", 0))))
        except (TypeError, ValueError, OverflowError):
            publicar_estado("ERROR: frecuencia inválida")
            guardar_evento(
                evento="ERROR_FREQ",
                comando="FREQ",
                mensaje="Frecuencia inválida",
                payload=data,
            )
            return

        if freq < FREQ_MIN_HZ or freq > FREQ_MAX_HZ:
            mensaje = (
                "ERROR: frecuencia fuera de rango "
                f"{FREQ_MIN_HZ}-{FREQ_MAX_HZ} Hz"
            )
            publicar_estado(mensaje)
            guardar_evento(
                evento="ERROR_FREQ",
                comando="FREQ",
                mensaje=mensaje,
                payload=data,
            )
            return

        enviar_a_arduino(f"FREQ {freq}")
        mensaje = f"Comando enviado a Arduino: FREQ {freq}"
        publicar_estado(mensaje)
        guardar_evento(
            evento="SET_FREQ",
            comando=f"FREQ {freq}",
            mensaje=mensaje,
            payload=data,
        )
        return

    if cmd in ["START", "DUTY"]:
        try:
            duty = float(data.get("duty", 0))
        except ValueError:
            publicar_estado("ERROR: duty inválido")
            guardar_evento(
                evento="ERROR_DUTY",
                mensaje="Duty inválido",
                payload=data
            )
            return

        if duty < 0 or duty > MAX_DUTY:
            publicar_estado(f"ERROR: duty fuera de rango 0-{MAX_DUTY:g}")
            guardar_evento(
                evento="ERROR_DUTY",
                duty=duty,
                mensaje="Duty fuera de rango",
                payload=data
            )
            return

        enviar_a_arduino(f"DUTY {duty}")
        publicar_estado(f"Comando enviado a Arduino: DUTY {duty}")

        guardar_evento(
            evento="START",
            comando="DUTY",
            duty=duty,
            mensaje=f"START con duty {duty}",
            payload=data
        )
        return

    if cmd == "STOP":
        enviar_a_arduino("STOP")
        publicar_estado("Comando enviado a Arduino: STOP")

        guardar_evento(
            evento="STOP",
            comando="STOP",
            mensaje="STOP solicitado",
            payload=data
        )
        return

    if cmd in ["SAFE_OFF", "ALL_OFF", "APAGADO_SEGURO"]:
        publicar_monitor(
            "SAFE_OFF", "Apagado seguro iniciado", estado="EN_PROCESO"
        )
        errores = []
        try:
            enviar_a_arduino("STOP")
        except Exception as e:
            errores.append(f"ESP32: {e}")

        # Se apagan las salidas existentes y las dos salidas nuevas del remolque.
        orden_apagado = [
            (RS485_OZONE_ADDRESS, 3),
            (RS485_OZONE_ADDRESS, 2),
            (RS485_OZONE_ADDRESS, 1),
            (RS485_ADDRESS, 1),
            (RS485_ADDRESS, 2),
            (RS485_ADDRESS, 8),
            (RS485_ADDRESS, 7),
            (RS485_ADDRESS, 6),
            (RS485_ADDRESS, 5),
            (RS485_ADDRESS, 4),
            (RS485_ADDRESS, 3),
        ]
        for direccion, canal in orden_apagado:
            nombre = SALIDAS_RS485[(direccion, canal)]
            try:
                controlar_salida_rs485(direccion, canal, False)
                publicar_monitor(
                    "RS485_CONFIRMADO",
                    f"MOD{direccion} CH{canal} {nombre}: OFF confirmado",
                    direccion=direccion,
                    canal=canal,
                    equipo=nombre,
                    orden="OFF",
                    confirmacion="OK",
                )
            except Exception as e:
                errores.append(f"MOD{direccion} CH{canal}: {e}")
                publicar_monitor(
                    "ERROR_RS485",
                    f"MOD{direccion} CH{canal} {nombre}: {e}",
                    direccion=direccion,
                    canal=canal,
                    equipo=nombre,
                    orden="OFF",
                    confirmacion="ERROR",
                )

        if errores:
            mensaje = "APAGADO SEGURO incompleto: " + "; ".join(errores)
            publicar_estado(mensaje)
            guardar_evento(evento="SAFE_OFF_ERROR", comando="SAFE_OFF", mensaje=mensaje, payload=data)
            publicar_monitor("SAFE_OFF", mensaje, estado="INCOMPLETO")
        else:
            mensaje = "APAGADO SEGURO confirmado: PWM detenido y ambos módulos RS485 en OFF"
            publicar_estado(mensaje)
            guardar_evento(evento="SAFE_OFF", comando="SAFE_OFF", mensaje=mensaje, payload=data)
            publicar_monitor("SAFE_OFF", mensaje, estado="CONFIRMADO")
        return

    if cmd == "VALVE":
        direccion = str(data.get("direction", "")).upper().strip()
        try:
            confirmaciones = controlar_valvula_direccional(direccion)
            mensaje = {
                "OPEN": "Orden de ABRIR confirmada por eco RS485 (MOD2 CH3 activo)",
                "CLOSE": "Orden de CERRAR confirmada por eco RS485 (MOD2 CH4 activo)",
                "STOP": "PARAR confirmado: MOD2 CH3 y CH4 apagados",
            }[direccion]
            print(f"[RS485] {mensaje}", flush=True)
            publicar_monitor(
                "RS485_CONFIRMADO",
                mensaje,
                direccion=RS485_ADDRESS,
                canales=[canal for canal, _ in confirmaciones],
                orden=direccion,
                confirmacion="ECO_RS485",
            )
            publicar_estado(mensaje)
        except Exception as e:
            mensaje = f"ERROR RS485 válvula MOD{RS485_ADDRESS} ({direccion}): {e}"
            print(f"[RS485 ERROR] {mensaje}", flush=True)
            publicar_monitor(
                "ERROR_RS485",
                mensaje,
                direccion=RS485_ADDRESS,
                canales=[3, 4],
                orden=direccion,
                confirmacion="ERROR",
            )
            publicar_estado(mensaje)
            guardar_evento(
                evento="ERROR_RS485",
                comando=f"VALVE {direccion}",
                mensaje=mensaje,
                payload=data,
            )
        return

    if cmd in ["OUTPUT", "SALIDA"]:
        try:
            direccion = int(data.get("address", data.get("direccion", RS485_ADDRESS)))
        except (TypeError, ValueError):
            direccion = 0
        try:
            canal = int(data.get("channel", data.get("canal", 0)))
        except (TypeError, ValueError):
            canal = 0
        state = str(data.get("state", "")).upper().strip()

        if (direccion, canal) not in SALIDAS_RS485 or state not in ["ON", "OFF"]:
            publicar_estado("ERROR: OUTPUT requiere una dirección/canal configurados y state ON u OFF")
            guardar_evento(evento="ERROR_OUTPUT", mensaje="Salida inválida", payload=data)
            return

        nombre = SALIDAS_RS485[(direccion, canal)]
        try:
            controlar_salida_rs485(direccion, canal, state == "ON")
            mensaje = f"MOD{direccion} CH{canal} {nombre}: {state} confirmado por RS485"
            print(f"[RS485] {mensaje}", flush=True)
            publicar_monitor(
                "RS485_CONFIRMADO",
                mensaje,
                direccion=direccion,
                canal=canal,
                equipo=nombre,
                orden=state,
                confirmacion="OK",
            )
            publicar_estado(mensaje)
            guardar_evento(
                evento=f"OUTPUT_{state}",
                comando=f"MOD{direccion} CH{canal} {state}",
                relay=state,
                mensaje=mensaje,
                payload=data,
            )
        except Exception as e:
            mensaje = f"ERROR RS485 MOD{direccion} CH{canal} {nombre}: {e}"
            print(f"[RS485 ERROR] {mensaje}", flush=True)
            publicar_monitor(
                "ERROR_RS485",
                mensaje,
                direccion=direccion,
                canal=canal,
                equipo=nombre,
                orden=state,
                confirmacion="ERROR",
            )
            publicar_estado(mensaje)
            guardar_evento(evento="ERROR_RS485", comando=f"MOD{direccion} CH{canal} {state}", mensaje=mensaje, payload=data)
        return

    if cmd == "RELAY":
        state = str(data.get("state", "")).upper().strip()
        if state not in ["ON", "OFF"]:
            publicar_estado("ERROR: RELAY requiere state ON u OFF")
            guardar_evento(evento="ERROR_RELAY", mensaje="State inválido", payload=data)
            return
        try:
            controlar_salida_rs485(RS485_ADDRESS, 1, state == "ON")
            mensaje = f"MOD{RS485_ADDRESS} CH1 contactor de trabajo: {state} confirmado por RS485"
            publicar_monitor("RS485_CONFIRMADO", mensaje, direccion=RS485_ADDRESS, canal=1, equipo="contactor_trabajo", orden=state, confirmacion="OK")
            publicar_estado(mensaje)
            guardar_evento(evento=f"RELAY_{state}", comando=f"RELAY {state}", relay=state, mensaje=mensaje, payload=data)
        except Exception as e:
            mensaje = f"ERROR RS485 MOD{RS485_ADDRESS} CH1 contactor de trabajo: {e}"
            publicar_monitor("ERROR_RS485", mensaje, direccion=RS485_ADDRESS, canal=1, equipo="contactor_trabajo", orden=state, confirmacion="ERROR")
            publicar_estado(mensaje)
            guardar_evento(evento="ERROR_RS485", comando=f"RELAY {state}", mensaje=mensaje, payload=data)
        return

    if cmd == "CAP":
        state = str(data.get("state", "")).upper().strip()
        if state not in ["ON", "OFF"]:
            publicar_estado("ERROR: CAP requiere state ON u OFF")
            guardar_evento(evento="ERROR_CAP", mensaje="State inválido", payload=data)
            return
        try:
            controlar_salida_rs485(RS485_ADDRESS, 2, state == "ON")
            mensaje = f"MOD{RS485_ADDRESS} CH2 carga de capacitores: {state} confirmado por RS485"
            publicar_monitor("RS485_CONFIRMADO", mensaje, direccion=RS485_ADDRESS, canal=2, equipo="carga_capacitores", orden=state, confirmacion="OK")
            publicar_estado(mensaje)
            guardar_evento(evento=f"CAP_{state}", comando=f"CAP {state}", relay=state, mensaje=mensaje, payload=data)
        except Exception as e:
            mensaje = f"ERROR RS485 MOD{RS485_ADDRESS} CH2 carga de capacitores: {e}"
            publicar_monitor("ERROR_RS485", mensaje, direccion=RS485_ADDRESS, canal=2, equipo="carga_capacitores", orden=state, confirmacion="ERROR")
            publicar_estado(mensaje)
            guardar_evento(evento="ERROR_RS485", comando=f"CAP {state}", mensaje=mensaje, payload=data)
        return

    if cmd == "STATUS":
        enviar_a_arduino("STATUS")
        publicar_estado("Comando enviado a Arduino: STATUS")

        guardar_evento(
            evento="STATUS",
            comando="STATUS",
            mensaje="STATUS solicitado",
            payload=data
        )
        return

    if cmd == "MEASURE":
        enviar_a_arduino("MEASURE")
        publicar_estado("Comando enviado a Arduino: MEASURE")

        guardar_evento(
            evento="MEASURE",
            comando="MEASURE",
            mensaje="Medición manual solicitada",
            payload=data
        )
        return

    publicar_estado(f"ERROR: comando no reconocido: {cmd}")

    guardar_evento(
        evento="ERROR_CMD",
        comando=cmd,
        mensaje="Comando no reconocido",
        payload=data
    )


def leer_serial_loop():
    global arduino

    while True:
        if arduino is None or not arduino.is_open:
            try:
                abrir_serial()
                publicar_estado("ESP32 reconectado al puerto serial")
            except Exception as e:
                print(f"[SERIAL] Esperando ESP32: {e}", flush=True)
                time.sleep(3)
                continue

        puerto_actual = arduino

        try:
            linea = puerto_actual.readline().decode("utf-8", errors="ignore").strip()

            if linea:
                print(f"[ARDUINO] {linea}")
                publicar_estado(linea)
                publicar_monitor("ESP32_RX", f"Respuesta ESP32: {linea}", respuesta=linea)

                if linea.startswith("LEVEL"):
                    data = parsear_medicion(linea)
                    data["ok"] = bool(data.get("VALID", 0))
                    if mqtt_client is not None:
                        mqtt_client.publish(TOPIC_LEVEL, json.dumps(data), qos=0, retain=True)
                    guardar_evento(
                        evento="MEDICION_NIVEL",
                        mensaje=f"Distancia de nivel: {data.get('DIST_CM', 'sin eco')} cm",
                        payload=data,
                    )

                elif linea.startswith("MEAS"):
                    data = parsear_medicion(linea)
                    medicion_id = guardar_medicion(data)
                    publicar_medicion(data, medicion_id)
                    print(f"[DB] Medición guardada Id={medicion_id}")

                elif linea.startswith("ALARM"):
                    guardar_evento(
                        evento="ALARMA",
                        mensaje=linea
                    )

                elif linea.startswith("STATUS"):
                    guardar_evento(
                        evento="STATUS_ARDUINO",
                        mensaje=linea
                    )

                elif "STOP" in linea:
                    guardar_evento(
                        evento="STOP_ARDUINO",
                        mensaje=linea
                    )

                elif "PWM START" in linea:
                    guardar_evento(
                        evento="PWM_START_ARDUINO",
                        mensaje=linea
                    )

        except Exception as e:
            print(f"[SERIAL ERROR] {e}", flush=True)

            with serial_lock:
                if arduino is puerto_actual:
                    try:
                        puerto_actual.close()
                    except Exception:
                        pass
                    arduino = None

            time.sleep(3)


def on_connect(client, userdata, flags, reason_code, properties=None):
    print(f"[MQTT] Conectado con código: {reason_code}")
    client.subscribe(TOPIC_CMD)

    publicar_estado("Raspberry bridge conectado a MQTT")
    publicar_monitor("SISTEMA", "Puente AtlCalTli-yollot conectado", estado="ACTIVO")
    guardar_evento(
        evento="BRIDGE_ON",
        mensaje="Bridge iniciado y conectado a MQTT"
    )


def on_message(client, userdata, msg):
    payload_texto = msg.payload.decode("utf-8", errors="ignore")
    print(f"[MQTT] {msg.topic}: {payload_texto}")

    if msg.topic == TOPIC_CMD:
        procesar_json(payload_texto)


def crear_cliente_mqtt():
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="raspberry_medio_puente_bridge"
        )
    except AttributeError:
        client = mqtt.Client(client_id="raspberry_medio_puente_bridge")

    client.on_connect = on_connect
    client.on_message = on_message

    return client


def main():
    global arduino
    global mqtt_client

    print("Iniciando bridge Raspberry...")
    print(f"Serial: {SERIAL_PORT}")
    print(
        f"RS485: {RS485_PORT} @ {RS485_BAUD}, "
        f"medidor {RS485_METER_ADDRESS}, relevadores {RS485_ADDRESS} y {RS485_OZONE_ADDRESS}"
    )
    print(f"Broker MQTT: {MQTT_BROKER}")
    print(f"Base de datos: {DB_NAME}")

    try:
        abrir_serial()
    except Exception as e:
        arduino = None
        print(f"[SERIAL] ESP32 no disponible al iniciar: {e}", flush=True)

    mqtt_client = crear_cliente_mqtt()
    mqtt_client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)

    hilo_serial = threading.Thread(target=leer_serial_loop, daemon=True)
    hilo_serial.start()
    hilo_medidor = threading.Thread(target=leer_medidor_loop, daemon=True)
    hilo_medidor.start()

    mqtt_client.loop_forever()


if __name__ == "__main__":
    main()
