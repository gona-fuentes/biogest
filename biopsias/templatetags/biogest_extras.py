from django import template

register = template.Library()


@register.filter
def rut_mask(rut):
    """RUT enmascarado para pantallas de trabajo (Ley 20.584): **.***.112-9."""
    from biopsias.views import rut_enmascarado
    return rut_enmascarado(rut)


@register.filter
def tiene_2fa(user):
    """True si la cuenta tiene un segundo factor confirmado (aplicación TOTP en el celular)."""
    if not getattr(user, 'is_authenticated', False):
        return False
    from two_factor.utils import default_device
    return default_device(user) is not None
