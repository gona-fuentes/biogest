from django.conf import settings
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from simple_history.models import HistoricalRecords
from simple_history.signals import pre_create_historical_record

from .models import Comentario, OrdenClinica, obtener_ip


@receiver(pre_create_historical_record)
def agregar_ip_al_historial(sender, **kwargs):
    """Completa la IP de origen en cada fila histórica (usuario e instante los pone simple_history)."""
    registro = kwargs.get('history_instance')
    if registro is None or not hasattr(registro, 'ip_origen'):
        return
    request = getattr(HistoricalRecords.context, 'request', None)
    registro.ip_origen = obtener_ip(request)


# ---------------------------------------------------------------------------
# Casos de un patólogo que deja de estar disponible.
# Si su cuenta se deshabilita o se elimina, sus órdenes abiertas vuelven a la
# bandeja como "Ingresada" y sin responsable, en vez de quedar "En Evaluación"
# a nombre de nadie. Cada cambio se guarda con save(), de modo que queda en el
# historial con el usuario, la IP y el instante.
# ---------------------------------------------------------------------------
def liberar_casos_abiertos(patologo, motivo):
    request = getattr(HistoricalRecords.context, 'request', None)
    actor = getattr(request, 'user', None)
    nombre = patologo.get_full_name() or patologo.username
    for orden in OrdenClinica.objects.filter(patologo=patologo).exclude(estado='Finalizado'):
        orden.patologo = None
        orden.estado = 'Ingresada'
        orden.save()
        if actor is not None and actor.is_authenticated and actor.pk != patologo.pk:
            Comentario.objects.create(
                examen=orden, user=actor, tipo='Asignación Médica',
                comentario=f"Caso devuelto a la bandeja sin patólogo: la cuenta de {nombre} fue {motivo}.",
            )


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def liberar_casos_al_deshabilitar(sender, instance, **kwargs):
    if not instance.is_active:
        liberar_casos_abiertos(instance, 'deshabilitada')


@receiver(pre_delete, sender=settings.AUTH_USER_MODEL)
def liberar_casos_al_eliminar(sender, instance, **kwargs):
    liberar_casos_abiertos(instance, 'eliminada')
