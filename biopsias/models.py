import secrets
import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from usuarios.models import Laboratorio


# ---------------------------------------------------------------------------
# Auditoría: cada registro histórico guarda también la IP de origen.
# El usuario y el instante exacto (con microsegundos) los pone
# django-simple-history a través de HistoryRequestMiddleware.
# Fundamento: Decreto 41 art. 12 y Ley N.° 21.459.
# ---------------------------------------------------------------------------
class HistorialConIP(models.Model):
    ip_origen = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        abstract = True


def obtener_ip(request):
    """IP del cliente; si hay proxy inverso (cPanel/Passenger) usa X-Forwarded-For."""
    if request is None:
        return None
    reenviada = request.META.get('HTTP_X_FORWARDED_FOR')
    if reenviada:
        return reenviada.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


class RegistroInmutableQuerySet(models.QuerySet):
    """Impide modificar o borrar en bloque registros que son evidencia."""

    def update(self, **kwargs):
        raise PermissionDenied("Registro de auditoría: no se permite modificar.")

    def delete(self):
        raise PermissionDenied("Registro de auditoría: no se permite eliminar.")


class RegistroInmutable(models.Model):
    """Base para tablas de solo inserción (append-only)."""

    objects = RegistroInmutableQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None and type(self).objects.filter(pk=self.pk).exists():
            raise PermissionDenied("Registro de auditoría: no se permite modificar.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Registro de auditoría: no se permite eliminar.")


# ---------------------------------------------------------------------------
# Entidades del dominio
# ---------------------------------------------------------------------------
class Paciente(models.Model):
    rut = models.CharField(max_length=20, unique=True)
    nombre_completo = models.CharField(max_length=255)
    nombre_social = models.CharField(max_length=150, null=True, blank=True, help_text="Circular N° 21 Minsal")
    fecha_nacimiento = models.DateField(null=True, blank=True)
    sexo = models.CharField(max_length=20, choices=[('M', 'Masculino'), ('F', 'Femenino'), ('O', 'Otro')], blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    consentimiento_firmado = models.FileField(upload_to='consentimientos/', null=True, blank=True, help_text="PDF firmado Ley 21.719")
    history = HistoricalRecords(bases=[HistorialConIP])

    @property
    def nombre_preferente(self):
        """Circular N° 21: se muestra primero el nombre social si existe."""
        return self.nombre_social or self.nombre_completo

    def __str__(self):
        if self.nombre_social:
            return f"{self.nombre_social} ({self.nombre_completo}) - {self.rut}"
        return f"{self.nombre_completo} - {self.rut}"


class Medico(models.Model):
    nombre = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    email = models.EmailField(blank=True, null=True)

    def __str__(self):
        return self.nombre


class TipoExamen(models.Model):
    nombre = models.CharField(max_length=150, unique=True)
    descripcion = models.TextField(blank=True, null=True)
    plantilla_preinforme = models.TextField(
        blank=True,
        null=True,
        verbose_name="Plantilla de Pre-Informe",
        help_text="Escriba la estructura predeterminada que verá el patólogo al redactar este examen."
    )
    activo = models.BooleanField(default=True)

    def __str__(self):
        return self.nombre


def errores_de_fechas(fecha_toma, fecha_recepcion, hoy=None):
    """
    Coherencia de las fechas de una orden. Una toma posterior a hoy o una recepción anterior
    a la toma no pueden ocurrir: indican un error de digitación o una alteración del registro,
    y romperían el cálculo del TAT (IG-01) y del plazo GES (IG-02).
    Devuelve un diccionario {campo: mensaje}; vacío si las fechas son coherentes.
    """
    hoy = hoy or timezone.localdate()
    errores = {}
    if fecha_toma and fecha_toma > hoy:
        errores['fecha_toma'] = f"La fecha de toma ({fecha_toma:%d/%m/%Y}) no puede ser posterior a hoy ({hoy:%d/%m/%Y})."
    if fecha_recepcion and fecha_recepcion > hoy:
        errores['fecha_recepcion'] = f"La fecha de recepción ({fecha_recepcion:%d/%m/%Y}) no puede ser posterior a hoy ({hoy:%d/%m/%Y})."
    elif fecha_toma and fecha_recepcion and fecha_recepcion < fecha_toma:
        errores['fecha_recepcion'] = (
            f"La fecha de recepción ({fecha_recepcion:%d/%m/%Y}) no puede ser anterior "
            f"a la fecha de toma ({fecha_toma:%d/%m/%Y})."
        )
    return errores


class OrdenClinica(models.Model):
    """
    Solicitud de estudio histopatológico. Una orden pertenece a un paciente
    y agrupa una o más muestras físicas (frascos), de modo que los datos del
    paciente se registran una sola vez aunque la orden traiga varias muestras.
    """
    numero_correlativo = models.CharField(max_length=100, unique=True)
    fecha_toma = models.DateField()
    fecha_recepcion = models.DateField()
    fecha_entrega = models.DateField(null=True, blank=True)

    paciente = models.ForeignKey(Paciente, on_delete=models.PROTECT, related_name='examenes')
    medico_solicitante = models.ForeignKey(Medico, on_delete=models.SET_NULL, null=True)
    cantidad_muestras = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    numero_fragmentos = models.PositiveIntegerField(validators=[MinValueValidator(1)])

    tincion_rutina = models.CharField(max_length=255, blank=True, null=True)
    tecnicas_especiales = models.TextField(blank=True, null=True)

    alerta_chat_patologo = models.BooleanField(default=False)
    alerta_chat_laboratorio = models.BooleanField(default=False)

    tipo_examen = models.ForeignKey(TipoExamen, on_delete=models.PROTECT)
    laboratorio = models.ForeignKey(Laboratorio, on_delete=models.PROTECT)
    patologo = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='examenes_asignados'
    )

    estado = models.CharField(max_length=50)  # 'Ingresada', 'En Evaluación', 'Finalizado'
    archivo_informe = models.FileField(upload_to='informes/', null=True, blank=True)
    galeria_imagenes = models.JSONField(null=True, blank=True)

    resultado_critico = models.BooleanField(default=False)
    informe_cerrado = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords(bases=[HistorialConIP])

    class Meta:
        verbose_name = "Orden clínica"
        verbose_name_plural = "Órdenes clínicas"

    def __str__(self):
        return f"{self.numero_correlativo} - {self.paciente.nombre_completo}"

    def save(self, *args, **kwargs):
        # Una orden sin patólogo responsable no puede figurar "En Evaluación": vuelve a "Ingresada"
        # y aparece en la bandeja como caso por tomar.
        if self.patologo_id is None and self.estado == 'En Evaluación':
            self.estado = 'Ingresada'
        super().save(*args, **kwargs)

    def clean(self):
        # Se valida en el modelo para que la regla rija en el formulario de recepción y en el admin
        errores = errores_de_fechas(self.fecha_toma, self.fecha_recepcion)
        if errores:
            raise ValidationError(errores)

    @property
    def informe_vigente(self):
        return self.informes.order_by('-version').first()

    # --- Disponibilidad para el patólogo ------------------------------------------------
    # La orden se asigna al registrarse (el plazo GES corre desde la recepción), pero el
    # patólogo solo puede diagnosticar cuando el material llegó a su etapa del recorrido.
    def _muestras_cargadas(self):
        # Usa las muestras precargadas con prefetch_related si existen (bandeja), sin consultas extra
        return list(self.muestras.all())

    @property
    def muestras_listas(self):
        return sum(1 for m in self._muestras_cargadas() if muestra_lista_para_diagnostico(m.estado))

    @property
    def lista_para_diagnostico(self):
        muestras = self._muestras_cargadas()
        return bool(muestras) and all(muestra_lista_para_diagnostico(m.estado) for m in muestras)

    @property
    def muestras_pendientes_laboratorio(self):
        return [m for m in self._muestras_cargadas() if not muestra_lista_para_diagnostico(m.estado)]

    def crear_muestras(self):
        """Crea las muestras que faltan hasta completar cantidad_muestras."""
        existentes = self.muestras.count()
        nuevas = []
        for n in range(existentes + 1, self.cantidad_muestras + 1):
            nuevas.append(Muestra.objects.create(
                orden=self,
                numero=n,
                codigo=f"{self.numero_correlativo}-{n:02d}",
            ))
        return nuevas


def generar_token_qr():
    # 128 bits aleatorios: no revela datos del paciente ni es predecible (RD-01)
    return secrets.token_hex(16).upper()


class Muestra(models.Model):
    """Frasco físico. Su identidad en el laboratorio es el token del código QR."""

    class Estado(models.TextChoices):
        INGRESADA = 'INGRESADA', 'Ingresada'
        VERIFICADA = 'VERIFICADA', 'Verificada en recepción'
        MACROSCOPIA = 'MACROSCOPIA', 'En macroscopía'
        PROCESAMIENTO = 'PROCESAMIENTO', 'En procesamiento histológico'
        DIAGNOSTICO = 'DIAGNOSTICO', 'Láminas entregadas al patólogo'
        ARCHIVADA = 'ARCHIVADA', 'Archivada'
        RETENIDA = 'RETENIDA', 'Retenida por discrepancia'

    orden = models.ForeignKey(OrdenClinica, on_delete=models.PROTECT, related_name='muestras')
    numero = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    codigo = models.CharField(max_length=110, unique=True)
    token_qr = models.CharField(max_length=32, unique=True, default=generar_token_qr, editable=False)
    descripcion = models.CharField(max_length=255, blank=True, help_text="Sitio anatómico o descripción del frasco")
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.INGRESADA)
    created_at = models.DateTimeField(auto_now_add=True)
    history = HistoricalRecords(bases=[HistorialConIP])

    class Meta:
        ordering = ['orden', 'numero']
        constraints = [
            models.UniqueConstraint(fields=['orden', 'numero'], name='muestra_numero_unico_por_orden'),
        ]

    def __str__(self):
        return self.codigo


# Orden del recorrido físico de una muestra (la retención por discrepancia queda fuera)
RECORRIDO_MUESTRA = ['INGRESADA', 'VERIFICADA', 'MACROSCOPIA', 'PROCESAMIENTO', 'DIAGNOSTICO', 'ARCHIVADA']


def muestra_lista_para_diagnostico(estado):
    """
    True si la muestra ya llegó a la etapa desde la que el patólogo puede diagnosticar.
    Por defecto es la entrega de láminas (DIAGNOSTICO). Si en el Servicio la macroscopía la hace
    el patólogo, se define BIOGEST_DIAGNOSTICO_DESDE=MACROSCOPIA en el .env.
    """
    desde = getattr(settings, 'BIOGEST_DIAGNOSTICO_DESDE', 'DIAGNOSTICO')
    if estado not in RECORRIDO_MUESTRA or desde not in RECORRIDO_MUESTRA:
        return False
    return RECORRIDO_MUESTRA.index(estado) >= RECORRIDO_MUESTRA.index(desde)


class EventoCustodia(RegistroInmutable):
    """
    Cada traspaso o verificación de una muestra. Solo inserción: una vez
    guardado no se puede modificar ni borrar desde la aplicación.
    """

    class Tipo(models.TextChoices):
        RECEPCION = 'RECEPCION', 'Recepción en el Servicio'
        VERIFICACION = 'VERIFICACION', 'Verificación frasco-orden por lectura QR'
        TRASPASO = 'TRASPASO', 'Traspaso de custodia'
        DISCREPANCIA = 'DISCREPANCIA', 'Discrepancia de identificación'
        RESOLUCION = 'RESOLUCION', 'Resolución de discrepancia'

    muestra = models.ForeignKey(Muestra, on_delete=models.PROTECT, related_name='eventos')
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    estado_anterior = models.CharField(max_length=20, blank=True)
    estado_nuevo = models.CharField(max_length=20, choices=Muestra.Estado.choices)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='eventos_custodia')
    ip_origen = models.GenericIPAddressField(null=True, blank=True)
    fecha_hora = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    observacion = models.TextField(blank=True)

    class Meta:
        ordering = ['-fecha_hora']
        verbose_name = "Evento de custodia"
        verbose_name_plural = "Eventos de custodia"

    def __str__(self):
        return f"{self.muestra.codigo} · {self.get_tipo_display()} · {self.fecha_hora:%d/%m/%Y %H:%M:%S}"


def ruta_informe(instance, filename):
    return f"informes/{instance.fecha_emision:%Y/%m}/{instance.orden.numero_correlativo}_v{instance.version}.pdf"


class Informe(RegistroInmutable):
    """
    Informe anatomopatológico emitido. El PDF se genera en el servidor y su
    huella SHA-256 se calcula sobre los bytes exactos del archivo guardado.
    Una reapertura no sobrescribe: la siguiente emisión crea una versión nueva.
    """
    orden = models.ForeignKey(OrdenClinica, on_delete=models.PROTECT, related_name='informes')
    version = models.PositiveSmallIntegerField(default=1)
    archivo = models.FileField(upload_to=ruta_informe)
    hash_sha256 = models.CharField(max_length=64, db_index=True)
    codigo_verificacion = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    emitido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='informes_emitidos')
    ip_origen = models.GenericIPAddressField(null=True, blank=True)
    fecha_emision = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ['orden', '-version']
        constraints = [
            models.UniqueConstraint(fields=['orden', 'version'], name='informe_version_unica'),
        ]

    def __str__(self):
        return f"Informe {self.orden.numero_correlativo} v{self.version}"


class RegistroAcceso(RegistroInmutable):
    """Quién vio qué ficha, orden o informe, cuándo y desde dónde (Decreto 41 art. 12)."""
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='accesos')
    accion = models.CharField(max_length=40)
    ruta = models.CharField(max_length=255)
    objeto_tipo = models.CharField(max_length=40, blank=True)
    objeto_id = models.CharField(max_length=40, blank=True)
    ip_origen = models.GenericIPAddressField(null=True, blank=True)
    fecha_hora = models.DateTimeField(default=timezone.now, editable=False, db_index=True)

    class Meta:
        ordering = ['-fecha_hora']
        verbose_name = "Registro de acceso"
        verbose_name_plural = "Registros de acceso"


class Comentario(models.Model):
    examen = models.ForeignKey(OrdenClinica, on_delete=models.CASCADE, related_name='comentarios')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    comentario = models.TextField()
    tipo = models.CharField(max_length=100)  # 'Nota interna', 'Cambio de estado', 'Apertura Admin'

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Comentario de {self.user} en {self.examen}"


class PlantillaPatologo(models.Model):
    patologo = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='plantillas_personales'
    )
    tipo_examen = models.ForeignKey(TipoExamen, on_delete=models.CASCADE, related_name='plantillas_patologo')
    titulo = models.CharField(max_length=150, help_text="Ej: Gastritis Crónica Antral Leve")
    texto_predefinido = models.TextField(help_text="Texto diagnóstico que se inyectará en el informe")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Plantilla Personal de Patólogo"
        verbose_name_plural = "Plantillas Personales de Patólogos"

    def __str__(self):
        return f"{self.patologo.username} - {self.tipo_examen.nombre}: {self.titulo}"
