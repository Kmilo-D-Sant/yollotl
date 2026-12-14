import json
import paho.mqtt.client as mqtt
import os

MQTT_BROKER = os.environ.get("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
TOPIC_MEAS = "reactor/medicion/status"


def on_connect(client, userdata, flags, reason_code, properties=None):
    print("Monitor conectado a Mosquitto")
    print("Esperando mediciones...")
    client.subscribe(TOPIC_MEAS)


def on_message(client, userdata, msg):
    texto = msg.payload.decode("utf-8", errors="ignore")

    try:
        data = json.loads(texto)
    except json.JSONDecodeError:
        print(texto)
        return

    print("-" * 70)
    print(f"Id:              {data.get('id')}")
    print(f"Fecha:           {data.get('fecha')}")
    print(f"Voltaje prueba:  {data.get('voltaje_prueba_v')} V")
    print(f"Corriente:       {data.get('corriente_a')} A")
    print(f"Delta:           {data.get('delta_a')} A")
    print(f"Voltaje sensor:  {data.get('voltaje_sensor_v')} V")
    print(f"ADC raw:         {data.get('adc_raw')}")
    print(f"ADC cero:        {data.get('adc_cero')}")
    print(f"Duty actual:     {data.get('duty_actual')} %")
    print(f"Duty objetivo:   {data.get('duty_objetivo')} %")
    print(f"PWM:             {data.get('pwm_estado')}")
    print(f"Relay:           {data.get('relay_estado')}")
    print(f"Alarma:          {data.get('alarma')}")


def crear_cliente():
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="monitor_mediciones_raspberry",
        )
    except AttributeError:
        client = mqtt.Client(client_id="monitor_mediciones_raspberry")

    client.on_connect = on_connect
    client.on_message = on_message
    return client


client = crear_cliente()
client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
client.loop_forever()
