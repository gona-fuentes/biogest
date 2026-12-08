from .models import RegistroAcceso, obtener_ip

# Vistas cuyo acceso se registra aunque solo se consulten (lectura).
# El Decreto 41 (art. 12) exige identificar quién accede a la ficha clínica.
VISTAS_AUDITADAS = {
    'lista_pacientes': ('LISTAR_FICHAS', ''),
    'detalle_paciente': ('VER_FICHA', 'paciente_id'),
    'detalle_muestra': ('VER_ORDEN', 'examen_id'),
    'generar_pdf': ('VER_INFORME', 'examen_id'),
    'imprimir_consentimiento': ('VER_CONSENTIMIENTO', 'paciente_id'),
    'etiqueta_qr': ('IMPRIMIR_ETIQUETAS', 'examen_id'),
    'exportar_excel': ('EXPORTAR_DATOS', ''),
    'historial_filtrado': ('CONSULTAR_HISTORIAL', ''),
    'verificar_informe': ('VERIFICAR_INFORME', ''),
}


class RegistroAccesoMiddleware:
    """Guarda un RegistroAcceso inmutable por cada consulta exitosa a una vista auditada."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        match = getattr(request, 'resolver_match', None)
        if (
            match is not None
            and match.url_name in VISTAS_AUDITADAS
            and request.user.is_authenticated
            and response.status_code == 200
        ):
            accion, parametro = VISTAS_AUDITADAS[match.url_name]
            objeto_id = str(match.kwargs.get(parametro, '')) if parametro else ''
            RegistroAcceso.objects.create(
                usuario=request.user,
                accion=accion,
                ruta=request.path[:255],
                objeto_tipo=parametro.replace('_id', '') if parametro else '',
                objeto_id=objeto_id,
                ip_origen=obtener_ip(request),
            )
        return response
