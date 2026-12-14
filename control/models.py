from django.db import models
from django.utils import timezone


class MedioPuenteEvento(models.Model):
    id = models.AutoField(db_column="Id", primary_key=True)
    fecha = models.DateTimeField(db_column="Fecha")
    origen = models.CharField(db_column="Origen", max_length=50)
    evento = models.CharField(db_column="Evento", max_length=80)
    comando = models.CharField(db_column="Comando", max_length=80, null=True, blank=True)
    duty = models.DecimalField(db_column="Duty", max_digits=6, decimal_places=2, null=True, blank=True)
    voltaje_prueba_v = models.DecimalField(db_column="VoltajePruebaV", max_digits=10, decimal_places=2, null=True, blank=True)
    frecuencia_hz = models.IntegerField(db_column="FrecuenciaHz", null=True, blank=True)
    pwm_estado = models.CharField(db_column="PwmEstado", max_length=10, null=True, blank=True)
    relay_estado = models.CharField(db_column="RelayEstado", max_length=10, null=True, blank=True)
    mensaje = models.TextField(db_column="Mensaje", null=True, blank=True)
    payload_json = models.TextField(db_column="PayloadJson", null=True, blank=True)

    class Meta:
        db_table = "medio_puente_eventos"
        ordering = ["-id"]

    def __str__(self):
        return f"{self.fecha} - {self.evento}"


class MedioPuenteMedicion(models.Model):
    id = models.AutoField(db_column="Id", primary_key=True)
    fecha = models.DateTimeField(db_column="Fecha")
    sensor = models.CharField(db_column="Sensor", max_length=80)
    voltaje_prueba_v = models.DecimalField(db_column="VoltajePruebaV", max_digits=10, decimal_places=2, null=True, blank=True)
    frecuencia_hz = models.IntegerField(db_column="FrecuenciaHz", null=True, blank=True)
    corriente_a = models.DecimalField(db_column="CorrienteA", max_digits=10, decimal_places=3, null=True, blank=True)
    delta_a = models.DecimalField(db_column="DeltaA", max_digits=10, decimal_places=3, null=True, blank=True)
    voltaje_sensor_v = models.DecimalField(db_column="VoltajeSensorV", max_digits=10, decimal_places=3, null=True, blank=True)
    adc_raw = models.DecimalField(db_column="AdcRaw", max_digits=10, decimal_places=2, null=True, blank=True)
    adc_cero = models.IntegerField(db_column="AdcCero", null=True, blank=True)
    duty_actual = models.DecimalField(db_column="DutyActual", max_digits=6, decimal_places=2, null=True, blank=True)
    duty_objetivo = models.DecimalField(db_column="DutyObjetivo", max_digits=6, decimal_places=2, null=True, blank=True)
    pwm_estado = models.CharField(db_column="PwmEstado", max_length=10, null=True, blank=True)
    relay_estado = models.CharField(db_column="RelayEstado", max_length=10, null=True, blank=True)
    alarma = models.CharField(db_column="Alarma", max_length=100, null=True, blank=True)
    payload_json = models.TextField(db_column="PayloadJson", null=True, blank=True)

    class Meta:
        db_table = "medio_puente_mediciones"
        ordering = ["-id"]

    def __str__(self):
        return f"{self.fecha} - {self.corriente_a} A"


class Reaccion(models.Model):
    inicio = models.DateTimeField(default=timezone.now)
    fin = models.DateTimeField(null=True, blank=True)
    duracion_segundos = models.PositiveIntegerField(default=0)
    frecuencia_hz = models.PositiveIntegerField(default=10000)
    duty = models.DecimalField(max_digits=6, decimal_places=2)
    motivo_fin = models.CharField(max_length=40, blank=True, default="")
    estado = models.CharField(max_length=16, default="ACTIVA")

    class Meta:
        db_table = "reacciones"
        ordering = ["-inicio"]

    def finalizar(self, motivo):
        if self.fin is None:
            self.fin = timezone.now()
            self.duracion_segundos = max(
                0, int((self.fin - self.inicio).total_seconds())
            )
        self.motivo_fin = motivo
        self.estado = "FINALIZADA"
        self.save(update_fields=[
            "fin", "duracion_segundos", "motivo_fin", "estado"
        ])

    def __str__(self):
        return f"Reacción {self.id} - {self.inicio:%Y-%m-%d %H:%M:%S}"
