import json
import os
import queue
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk

import paho.mqtt.client as mqtt


MQTT_BROKER = os.environ.get("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
TOPIC_MONITOR = "reactor/monitor/eventos"
TOPIC_MEAS = "reactor/medicion/status"
APP_DIR = Path(__file__).resolve().parent


class MonitorYollot:
    def __init__(self, root):
        self.root = root
        self.cola = queue.Queue()
        self.root.title("AtlCalTli-yollot · Monitor del reactor")
        self.root.geometry("1120x700")
        self.root.minsize(900, 560)
        self.root.configure(bg="#eef5ee")

        self.estado_mqtt = tk.StringVar(value="Conectando con el reactor…")
        self.estado_safe = tk.StringVar(value="Apagado seguro: sin ejecutar")
        self.estado_esp32 = tk.StringVar(value="ESP32: esperando actividad")
        self.ultima_medicion = tk.StringVar(value="Medición: esperando datos")

        self._crear_interfaz()
        self._crear_mqtt()
        self.root.after(100, self._procesar_cola)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

    def _crear_interfaz(self):
        cabecera = tk.Frame(self.root, bg="#087f23", padx=18, pady=10)
        cabecera.pack(fill="x")

        ruta_logo = APP_DIR / "assets" / "atlcatli-yollot.png"
        if ruta_logo.exists():
            logo_original = tk.PhotoImage(file=str(ruta_logo))
            factor = max(1, logo_original.width() // 200)
            self.logo = logo_original.subsample(factor, factor)
            tk.Label(cabecera, image=self.logo, bg="#087f23").pack(side="left")

        textos = tk.Frame(cabecera, bg="#087f23")
        textos.pack(side="left", padx=18)
        tk.Label(
            textos, text="AtlCalTli-yollot", fg="white", bg="#087f23",
            font=("DejaVu Sans", 24, "bold"),
        ).pack(anchor="w")
        tk.Label(
            textos, text="Monitor local del reactor · solo supervisión",
            fg="#dff5e3", bg="#087f23", font=("DejaVu Sans", 12),
        ).pack(anchor="w")

        estado = tk.Frame(self.root, bg="#eef5ee", padx=16, pady=10)
        estado.pack(fill="x")
        for variable in (
            self.estado_mqtt, self.estado_safe, self.estado_esp32,
            self.ultima_medicion,
        ):
            tk.Label(
                estado, textvariable=variable, anchor="w", bg="#eef5ee",
                fg="#17351d", font=("DejaVu Sans", 10, "bold"),
            ).pack(fill="x", pady=2)

        columnas = ("hora", "tipo", "canal", "equipo", "orden", "confirmacion", "mensaje")
        marco = tk.Frame(self.root, bg="#eef5ee", padx=16, pady=4)
        marco.pack(fill="both", expand=True)
        self.tabla = ttk.Treeview(marco, columns=columnas, show="headings")
        titulos = {
            "hora": "Hora", "tipo": "Evento", "canal": "Canal",
            "equipo": "Equipo", "orden": "ON/OFF", "confirmacion": "RS485",
            "mensaje": "Detalle",
        }
        anchos = {"hora": 85, "tipo": 145, "canal": 60, "equipo": 180,
                  "orden": 70, "confirmacion": 85, "mensaje": 410}
        for columna in columnas:
            self.tabla.heading(columna, text=titulos[columna])
            self.tabla.column(columna, width=anchos[columna], anchor="w")
        self.tabla.tag_configure("error", foreground="#b00020")
        self.tabla.tag_configure("ok", foreground="#087f23")
        barra = ttk.Scrollbar(marco, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=barra.set)
        self.tabla.pack(side="left", fill="both", expand=True)
        barra.pack(side="right", fill="y")

        pie = tk.Frame(self.root, bg="#d9eadb", padx=16, pady=8)
        pie.pack(fill="x")
        tk.Label(
            pie,
            text="Esta ventana no envía órdenes. El paro físico sigue siendo indispensable.",
            bg="#d9eadb", fg="#315a38",
        ).pack(side="left")
        ttk.Button(pie, text="Limpiar historial", command=self._limpiar).pack(side="right")

    def _crear_mqtt(self):
        try:
            self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="monitor_local_yollot")
        except AttributeError:
            self.cliente = mqtt.Client(client_id="monitor_local_yollot")
        self.cliente.on_connect = self._on_connect
        self.cliente.on_disconnect = self._on_disconnect
        self.cliente.on_message = self._on_message
        try:
            self.cliente.connect_async(MQTT_BROKER, MQTT_PORT, keepalive=60)
            self.cliente.loop_start()
        except Exception as exc:
            self.cola.put(("error", {"mensaje": f"No fue posible iniciar MQTT: {exc}"}))

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        client.subscribe([(TOPIC_MONITOR, 0), (TOPIC_MEAS, 0)])
        self.cola.put(("conexion", {"ok": True}))

    def _on_disconnect(self, client, userdata, disconnect_flags=None, reason_code=None, properties=None):
        self.cola.put(("conexion", {"ok": False}))

    def _on_message(self, client, userdata, msg):
        try:
            datos = json.loads(msg.payload.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            datos = {"mensaje": msg.payload.decode("utf-8", errors="replace")}
        self.cola.put(("medicion" if msg.topic == TOPIC_MEAS else "evento", datos))

    def _procesar_cola(self):
        while True:
            try:
                tipo, datos = self.cola.get_nowait()
            except queue.Empty:
                break
            if tipo == "conexion":
                self.estado_mqtt.set("MQTT: conectado" if datos["ok"] else "MQTT: desconectado; reintentando…")
            elif tipo == "medicion":
                self.ultima_medicion.set(
                    f"Medición: {datos.get('corriente_a', '—')} A · "
                    f"PWM {datos.get('pwm_estado', '—')} · duty {datos.get('duty_actual', '—')} %"
                )
            else:
                self._agregar_evento(datos, error=(tipo == "error"))
        self.root.after(100, self._procesar_cola)

    def _agregar_evento(self, datos, error=False):
        fecha = str(datos.get("fecha", ""))
        try:
            hora = datetime.fromisoformat(fecha).strftime("%H:%M:%S")
        except ValueError:
            hora = datetime.now().strftime("%H:%M:%S")
        evento = str(datos.get("tipo", "ERROR" if error else "EVENTO"))
        valores = (
            hora, evento, datos.get("canal", "—"), datos.get("equipo", "—"),
            datos.get("orden", "—"), datos.get("confirmacion", "—"),
            datos.get("mensaje", ""),
        )
        etiqueta = "error" if error or "ERROR" in evento else "ok" if datos.get("confirmacion") == "OK" else ""
        self.tabla.insert("", 0, values=valores, tags=(etiqueta,) if etiqueta else ())
        hijos = self.tabla.get_children()
        if len(hijos) > 500:
            self.tabla.delete(*hijos[500:])
        if evento == "SAFE_OFF":
            self.estado_safe.set(f"Apagado seguro: {datos.get('estado', 'evento recibido')}")
        if evento.startswith("ESP32"):
            self.estado_esp32.set(f"ESP32: {datos.get('mensaje', '')}")

    def _limpiar(self):
        self.tabla.delete(*self.tabla.get_children())


if __name__ == "__main__":
    ventana = tk.Tk()
    MonitorYollot(ventana)
    ventana.mainloop()
