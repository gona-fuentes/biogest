from django.db import migrations


def crear_muestras(apps, schema_editor):
    """Cada orden existente recibe una Muestra por cada frasco declarado en cantidad_muestras."""
    import secrets
    OrdenClinica = apps.get_model('biopsias', 'OrdenClinica')
    Muestra = apps.get_model('biopsias', 'Muestra')
    for orden in OrdenClinica.objects.all():
        existentes = Muestra.objects.filter(orden=orden).count()
        for n in range(existentes + 1, max(orden.cantidad_muestras, 1) + 1):
            Muestra.objects.create(
                orden=orden,
                numero=n,
                codigo=f"{orden.numero_correlativo}-{n:02d}",
                token_qr=secrets.token_hex(16).upper(),
                estado='ARCHIVADA' if orden.estado == 'Finalizado' else 'INGRESADA',
            )


class Migration(migrations.Migration):

    dependencies = [
        ('biopsias', '0007_trazabilidad_muestras_custodia_informes'),
    ]

    operations = [
        migrations.RunPython(crear_muestras, migrations.RunPython.noop),
    ]
