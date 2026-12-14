from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("control", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Reaccion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("inicio", models.DateTimeField(default=django.utils.timezone.now)),
                ("fin", models.DateTimeField(blank=True, null=True)),
                ("duracion_segundos", models.PositiveIntegerField(default=0)),
                ("frecuencia_hz", models.PositiveIntegerField(default=10000)),
                ("duty", models.DecimalField(decimal_places=2, max_digits=6)),
                ("motivo_fin", models.CharField(blank=True, default="", max_length=40)),
                ("estado", models.CharField(default="ACTIVA", max_length=16)),
            ],
            options={
                "db_table": "reacciones",
                "ordering": ["-inicio"],
            },
        ),
    ]
