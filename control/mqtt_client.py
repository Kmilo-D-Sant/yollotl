import json
import time
import paho.mqtt.client as mqtt
from django.conf import settings


def crear_cliente():
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="django-control-medio-puente-rpi"
        )
    except AttributeError:
        client = mqtt.Client(client_id="django-control-medio-puente-rpi")

    return client


def publicar_comando(payload: dict):
    payload["source"] = "django_raspberry"
    payload["timestamp"] = time.time()

    mensaje = json.dumps(payload)

    client = crear_cliente()

    try:
        client.connect(
            settings.MQTT_BROKER_HOST,
            settings.MQTT_BROKER_PORT,
            keepalive=60
        )

        client.loop_start()

        result = client.publish(
            settings.MQTT_TOPIC_CMD,
            mensaje,
            qos=1
        )

        result.wait_for_publish(timeout=5)

        client.loop_stop()
        client.disconnect()

        if result.is_published():
            return True, "Comando enviado correctamente"

        return False, "No se pudo publicar el comando MQTT"

    except Exception as e:
        return False, f"Error MQTT: {e}"
