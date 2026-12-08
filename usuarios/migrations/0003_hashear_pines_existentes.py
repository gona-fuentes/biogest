from django.contrib.auth.hashers import identify_hasher, make_password
from django.db import migrations


def hashear_pines(apps, schema_editor):
    User = apps.get_model('usuarios', 'User')
    for usuario in User.objects.exclude(pin_firma__isnull=True).exclude(pin_firma=''):
        try:
            identify_hasher(usuario.pin_firma)
            continue  # ya está hasheado
        except ValueError:
            pass
        usuario.pin_firma = make_password(usuario.pin_firma)
        usuario.save(update_fields=['pin_firma'])


class Migration(migrations.Migration):

    dependencies = [
        ('usuarios', '0002_pin_firma_con_hash'),
    ]

    operations = [
        migrations.RunPython(hashear_pines, migrations.RunPython.noop),
    ]
