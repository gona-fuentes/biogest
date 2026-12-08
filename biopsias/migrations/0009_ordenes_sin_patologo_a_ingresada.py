from django.db import migrations


def corregir_estado(apps, schema_editor):
    """
    Órdenes que quedaron "En Evaluación" sin patólogo (por ejemplo, porque se eliminó
    la cuenta del patólogo asignado) pasan a "Ingresada" para volver a la bandeja.
    """
    OrdenClinica = apps.get_model('biopsias', 'OrdenClinica')
    OrdenClinica.objects.filter(patologo__isnull=True, estado='En Evaluación').update(estado='Ingresada')


class Migration(migrations.Migration):

    dependencies = [
        ('biopsias', '0008_crear_muestras_existentes'),
    ]

    operations = [
        migrations.RunPython(corregir_estado, migrations.RunPython.noop),
    ]
