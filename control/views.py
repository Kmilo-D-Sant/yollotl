import json
import math
import os
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import MedioPuenteEvento, MedioPuenteMedicion, Reaccion
from .mqtt_client import publicar_comando


RS485_ADDRESS = int(os.environ.get("RS485_ADDRESS", "2"))
RS485_OZONE_ADDRESS = int(os.environ.get("RS485_OZONE_ADDRESS", "3"))

SALIDAS_RS485 = [
    {"address": RS485_ADDRESS, "channel": 1, "key": "m1c1", "label": "Contactor de trabajo", "disabled": False},
    {"address": RS485_ADDRESS, "channel": 2, "key": "m1c2", "label": "Carga de capacitores", "disabled": False},
    {"address": RS485_ADDRESS, "channel": 3, "key": "m1c3", "label": "Válvula del reactor", "kind": "valve", "hidden": False, "disabled": False},
    {"address": RS485_ADDRESS, "channel": 4, "key": "m1c4", "label": "Cierre de válvula", "hidden": True, "disabled": False},
    {"address": RS485_ADDRESS, "channel": 5, "key": "m1c5", "label": "Bomba prefiltro", "disabled": False},
    {"address": RS485_ADDRESS, "channel": 6, "key": "m1c6", "label": "Bomba para llenar el DAF", "disabled": False},
    {"address": RS485_ADDRESS, "channel": 7, "key": "m1c7", "label": "Llena el reactor", "disabled": False},
    {"address": RS485_ADDRESS, "channel": 8, "key": "m1c8", "label": "UV", "disabled": False},
    {"address": RS485_OZONE_ADDRESS, "channel": 1, "key": "m2c1", "label": "Auxiliar", "disabled": False},
    {"address": RS485_OZONE_ADDRESS, "channel": 2, "key": "m2c2", "label": "Encender ozono", "disabled": False},
    {"address": RS485_OZONE_ADDRESS, "channel": 3, "key": "m2c3", "label": "Bomba de salida de lodos", "disabled": False},
]

SALIDAS_POR_PAR = {
    (salida["address"], salida["channel"]): salida
    for salida in SALIDAS_RS485
}


def enviar_mqtt(payload):
    try:
        publicar_comando(payload)
        return True, "Comando enviado correctamente"
    except Exception as exc:
        return False, f"Error al enviar MQTT: {exc}"


def reaccion_activa():
    return Reaccion.objects.filter(estado="ACTIVA", fin__isnull=True).first()


def segundos_reaccion(reaccion):
    if not reaccion:
        return 0
    final = reaccion.fin or timezone.now()
    return max(0, int((final - reaccion.inicio).total_seconds()))


def estados_salidas():
    estados = {
        salida["key"]: ("DISABLED" if salida["disabled"] else "OFF")
        for salida in SALIDAS_RS485
    }
    pendientes = {
        salida["key"] for salida in SALIDAS_RS485 if not salida["disabled"]
    }

    for evento in MedioPuenteEvento.objects.order_by("-id")[:250]:
        if not pendientes:
            break
        if evento.evento == "SAFE_OFF":
            for key in pendientes:
                estados[key] = "OFF"
            break
        if evento.evento not in ("OUTPUT_ON", "OUTPUT_OFF"):
            continue
        try:
            data = json.loads(evento.payload_json or "{}")
            address = int(data.get("address", data.get("direccion", RS485_ADDRESS)))
            channel = int(data.get("channel", data.get("canal", 0)))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        salida = SALIDAS_POR_PAR.get((address, channel))
        if not salida or salida["key"] not in pendientes:
            continue
        estados[salida["key"]] = "ON" if evento.evento == "OUTPUT_ON" else "OFF"
        pendientes.remove(salida["key"])
    return estados


def index(request):
    activa = reaccion_activa()
    return render(request, "control/index.html", {
        "frecuencia": 10000,
        "duty_actual": "1",
        "salidas_rs485": SALIDAS_RS485,
        "estados_salidas": estados_salidas(),
        "reaccion_activa": activa,
        "segundos_reaccion": segundos_reaccion(activa),
    })


def historial(request):
    return render(request, "control/historial.html", {
        "reacciones": Reaccion.objects.all()[:100],
        "mediciones": MedioPuenteMedicion.objects.all()[:100],
        "eventos": MedioPuenteEvento.objects.all()[:100],
    })


@csrf_exempt
def api_comando(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "Método no permitido. Usa POST."}, status=405)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception:
        return JsonResponse({"ok": False, "error": "JSON inválido."}, status=400)

    cmd = str(data.get("cmd", "")).upper().strip()
    payload = None

    if cmd in ("SET_FREQ", "FREQ", "FREQUENCY"):
        try:
            freq = int(float(data.get("freq", data.get("frecuencia", 10000))))
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Frecuencia inválida."}, status=400)
        if not 1000 <= freq <= 20000:
            return JsonResponse({"ok": False, "error": "Usa una frecuencia de 1000 a 20000 Hz."}, status=400)
        payload = {"cmd": "SET_FREQ", "freq": freq}

    elif cmd in ("START", "DUTY"):
        try:
            duty = float(data.get("duty", 0))
            freq = int(float(data.get("freq", 10000)))
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Duty o frecuencia inválidos."}, status=400)
        if not 0 <= duty <= settings.MAX_DUTY:
            return JsonResponse({"ok": False, "error": f"Usa duty de 0 a {settings.MAX_DUTY:g}%."}, status=400)
        if not 1000 <= freq <= 20000:
            return JsonResponse({"ok": False, "error": "Usa una frecuencia de 1000 a 20000 Hz."}, status=400)
        payload = {"cmd": "START", "duty": duty}

    elif cmd == "STOP":
        payload = {"cmd": "STOP"}

    elif cmd in ("SAFE_OFF", "ALL_OFF", "APAGADO_SEGURO"):
        payload = {"cmd": "SAFE_OFF"}

    elif cmd in ("OUTPUT", "SALIDA"):
        try:
            address = int(data.get("address", data.get("direccion", RS485_ADDRESS)))
            channel = int(data.get("channel", data.get("canal", 0)))
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Dirección o canal inválidos."}, status=400)
        state = str(data.get("state", "")).upper().strip()
        salida = SALIDAS_POR_PAR.get((address, channel))
        if not salida or state not in ("ON", "OFF"):
            return JsonResponse({"ok": False, "error": "Salida RS485 inválida."}, status=400)
        if salida["disabled"]:
            return JsonResponse({"ok": False, "error": f"La salida {salida['label']} está deshabilitada temporalmente."}, status=409)
        payload = {"cmd": "OUTPUT", "address": address, "channel": channel, "state": state}

    elif cmd == "VALVE":
        direction = str(data.get("direction", "")).upper().strip()
        if direction not in ("OPEN", "CLOSE", "STOP"):
            return JsonResponse({"ok": False, "error": "Usa OPEN, CLOSE o STOP para la válvula."}, status=400)
        payload = {"cmd": "VALVE", "direction": direction}

    elif cmd == "STATUS":
        payload = {"cmd": "STATUS"}

    elif cmd == "MEASURE":
        payload = {"cmd": "MEASURE"}

    elif cmd in ("TARE", "ZERO"):
        payload = {"cmd": "TARE"}

    else:
        return JsonResponse({"ok": False, "error": f"Comando no reconocido: {cmd}"}, status=400)

    ok, mensaje = enviar_mqtt(payload)
    if not ok:
        return JsonResponse({"ok": False, "error": mensaje}, status=500)

    if cmd in ("START", "DUTY"):
        activa = reaccion_activa()
        if activa is None:
            activa = Reaccion.objects.create(duty=duty, frecuencia_hz=freq)
        else:
            activa.duty = duty
            activa.frecuencia_hz = freq
            activa.save(update_fields=["duty", "frecuencia_hz"])
    elif cmd in ("STOP", "SAFE_OFF", "ALL_OFF", "APAGADO_SEGURO"):
        activa = reaccion_activa()
        if activa:
            activa.finalizar("APAGADO SEGURO" if payload["cmd"] == "SAFE_OFF" else "STOP PWM")

    return JsonResponse({"ok": True, "mensaje": mensaje, "payload": payload})


def api_estado(request):
    activa = reaccion_activa()
    return JsonResponse({
        "ok": True,
        "reaccion": {
            "activa": bool(activa),
            "inicio": activa.inicio.isoformat() if activa else None,
            "segundos": segundos_reaccion(activa),
        },
        "salidas": estados_salidas(),
        "fecha": timezone.localtime().isoformat(),
    })


def ultima_medicion_api(request):
    medicion = MedioPuenteMedicion.objects.first()
    if not medicion:
        return JsonResponse({"ok": False, "mensaje": "Sin mediciones registradas."})
    return JsonResponse({
        "ok": True,
        "id": medicion.id,
        "fecha": medicion.fecha.strftime("%Y-%m-%d %H:%M:%S"),
        "frecuencia_hz": medicion.frecuencia_hz,
        "corriente_a": float(medicion.corriente_a) if medicion.corriente_a is not None else None,
        "duty_actual": float(medicion.duty_actual) if medicion.duty_actual is not None else None,
        "duty_objetivo": float(medicion.duty_objetivo) if medicion.duty_objetivo is not None else None,
        "pwm_estado": medicion.pwm_estado,
        "alarma": medicion.alarma or "-",
    })


def api_telemetria(request):
    def ultimo(evento):
        registro = MedioPuenteEvento.objects.filter(evento=evento).order_by("-id").first()
        if not registro:
            return None
        try:
            datos = json.loads(registro.payload_json or "{}")
        except json.JSONDecodeError:
            datos = {}
        return {"fecha": registro.fecha.isoformat(), "mensaje": registro.mensaje, **datos}

    return JsonResponse({
        "ok": True,
        "nivel": ultimo("MEDICION_NIVEL"),
        "potencia": ultimo("MEDICION_POTENCIA"),
    })


def _datos_evento(evento):
    try:
        return json.loads(evento.payload_json or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def _ultima_energia_medidor():
    evento = MedioPuenteEvento.objects.filter(
        evento="MEDICION_POTENCIA"
    ).order_by("-id").first()
    if not evento:
        return None, "Aún no hay lecturas del medidor guardadas."
    if (timezone.now() - evento.fecha).total_seconds() > 30:
        return None, "La última lectura del medidor tiene más de 30 segundos. Revisa el bridge RS-485."
    data = _datos_evento(evento)
    if data.get("ok") is False:
        return None, data.get("error", "El medidor reportó un error RS-485.")
    try:
        energia = float(data["energia_importacion_kWh"])
    except (KeyError, TypeError, ValueError):
        return None, "Falta la lectura de energía acumulada; espera una lectura del bridge."
    if not math.isfinite(energia) or energia < 0:
        return None, "El medidor entregó una lectura de energía inválida."
    return {"kWh": energia, "fecha": evento.fecha.isoformat()}, None


def _ultimo_evento_consumo():
    return MedioPuenteEvento.objects.filter(
        evento__in=("CONSUMO_INICIO", "CONSUMO_FIN")
    ).order_by("-id").first()


def _historial_consumo():
    filas = []
    for evento in MedioPuenteEvento.objects.filter(evento="CONSUMO_FIN").order_by("-id")[:20]:
        data = _datos_evento(evento)
        filas.append({
            "nombre": data.get("nombre") or "Conteo de consumo",
            "inicio": data.get("inicio"),
            "fin": data.get("fin"),
            "consumo_kWh": data.get("consumo_kWh"),
            "duracion_segundos": data.get("duracion_segundos"),
        })
    return filas


def _estado_consumo():
    ultimo = _ultimo_evento_consumo()
    lectura, error = _ultima_energia_medidor()
    activo = None
    if ultimo and ultimo.evento == "CONSUMO_INICIO":
        data = _datos_evento(ultimo)
        inicial = float(data.get("lectura_inicial_kWh", 0))
        activo = {
            "nombre": data.get("nombre") or "Conteo de consumo",
            "inicio": data.get("inicio") or ultimo.fecha.isoformat(),
            "lectura_inicial_kWh": inicial,
            "consumo_actual_kWh": max(0.0, lectura["kWh"] - inicial) if lectura else None,
        }
    return {
        "ok": True,
        "activo": activo,
        "lectura_actual_kWh": lectura["kWh"] if lectura else None,
        "error_medidor": error,
        "historial": _historial_consumo(),
    }


@csrf_exempt
def api_consumo(request):
    if request.method == "GET":
        return JsonResponse(_estado_consumo())
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "Usa GET o POST."}, status=405)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "JSON inválido."}, status=400)

    accion = str(data.get("accion", "")).lower().strip()
    if accion not in ("iniciar", "terminar"):
        return JsonResponse({"ok": False, "error": "La acción debe ser iniciar o terminar."}, status=400)

    with transaction.atomic():
        ultimo = _ultimo_evento_consumo()
        esta_activo = bool(ultimo and ultimo.evento == "CONSUMO_INICIO")
        if accion == "iniciar" and esta_activo:
            return JsonResponse({"ok": False, "error": "Ya hay un conteo activo."}, status=409)
        if accion == "terminar" and not esta_activo:
            return JsonResponse({"ok": False, "error": "No hay un conteo activo que terminar."}, status=409)

        lectura, error = _ultima_energia_medidor()
        if not lectura:
            return JsonResponse({"ok": False, "error": error}, status=503)
        ahora = timezone.now()

        if accion == "iniciar":
            nombre = str(data.get("nombre", "")).strip()[:80]
            payload = {
                "nombre": nombre,
                "inicio": lectura["fecha"],
                "lectura_inicial_kWh": lectura["kWh"],
                "fecha_lectura_medidor": lectura["fecha"],
            }
            MedioPuenteEvento.objects.create(
                fecha=ahora,
                origen="web",
                evento="CONSUMO_INICIO",
                comando="INICIAR_CONTEO_KWH",
                mensaje=f"Inicio de conteo de energía: {nombre or 'sin nombre'}",
                payload_json=json.dumps(payload, ensure_ascii=False),
            )
            return JsonResponse({"ok": True, "mensaje": "Conteo iniciado.", **_estado_consumo()})

        inicio_evento = ultimo
        inicio_data = _datos_evento(inicio_evento)
        energia_inicial = float(inicio_data.get("lectura_inicial_kWh", 0))
        consumo = lectura["kWh"] - energia_inicial
        if consumo < -0.000001:
            return JsonResponse({
                "ok": False,
                "error": "El contador acumulado del medidor disminuyó. No guardé el intervalo; revisa si reiniciaron el medidor.",
            }, status=409)
        consumo = max(0.0, consumo)
        inicio_medicion = datetime.fromisoformat(
            inicio_data.get("fecha_lectura_medidor", inicio_evento.fecha.isoformat())
        )
        fin_medicion = datetime.fromisoformat(lectura["fecha"])
        duracion = max(0, int((fin_medicion - inicio_medicion).total_seconds()))
        payload = {
            "nombre": inicio_data.get("nombre", ""),
            "inicio": inicio_data.get("inicio") or inicio_medicion.isoformat(),
            "fin": fin_medicion.isoformat(),
            "lectura_inicial_kWh": energia_inicial,
            "lectura_final_kWh": lectura["kWh"],
            "consumo_kWh": consumo,
            "duracion_segundos": duracion,
            "fecha_lectura_final_medidor": lectura["fecha"],
        }
        MedioPuenteEvento.objects.create(
            fecha=ahora,
            origen="web",
            evento="CONSUMO_FIN",
            comando="TERMINAR_CONTEO_KWH",
            mensaje=f"Consumo del intervalo: {consumo:.6f} kWh",
            payload_json=json.dumps(payload, ensure_ascii=False),
        )
        return JsonResponse({"ok": True, "mensaje": "Conteo terminado y guardado.", **_estado_consumo()})
