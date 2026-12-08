from django.conf import settings
from django.db import migrations


class Migration(migrations.Migration):
    """Examen pasa a llamarse OrdenClinica, como en el diseño del informe."""

    dependencies = [
        ('biopsias', '0005_paciente_nombre_social'),
        ('usuarios', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RenameModel('Examen', 'OrdenClinica'),
        migrations.RenameModel('HistoricalExamen', 'HistoricalOrdenClinica'),
    ]
