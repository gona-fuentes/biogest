import csv
import re
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.db.models.functions import TruncMonth
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone

from .forms import OrdenClinicaForm, PlantillaPatologoForm
from .models import (
    Comentario, EventoCustodia, Informe, Medico, Muestra, OrdenClinica,
    Paciente, PlantillaPatologo, TipoExamen, obtener_ip,
)
from .utils import (
    cargar_weasyprint, emitir_informe, enviar_informe_por_correo, qr_svg,
    sha256_de_bytes, verificar_integridad,
)

User = get_user_model()

# Un usuario autenticado sin el rol requerido recibe un 403, no un nuevo login.
SIN_PERMISO = settings.ACCESO_DENEGADO_URL

LARGO_MAXIMO_CHAT = 1000

GRUPO_LABORATORIO = 'Laboratorio'
GRUPO_PATOLOGO = 'Patólogo'


# --- FUNCIONES DE UTILIDAD Y VALIDACIÓN DE ROLES ---
def es_laboratorio(user):
    return user.groups.filter(name=GRUPO_LABORATORIO).exists() or user.is_superuser

def es_patologo(user):
    return user.groups.filter(name=GRUPO_PATOLOGO).exists() or user.is_superuser

def es_personal_autorizado(user):
    return user.groups.filter(name__in=[GRUPO_LABORATORIO, GRUPO_PATOLOGO]).exists() or user.is_superuser


def rut_enmascarado(rut):
    """Ley 20.584: en pantallas operativas basta con los últimos dígitos del RUT."""
    limpio = limpiar_rut(rut)
    if len(limpio) < 4:
        return '***'
    return f"**.***.{limpio[-4:-1]}-{limpio[-1]}"


def patologos_activos():
    return User.objects.filter(groups__name=GRUPO_PATOLOGO, is_active=True).distinct()


def ordenes_en_bandeja(user):
    """
    Órdenes que aparecen en la bandeja de patología: las no finalizadas que no tienen
    responsable y las asignadas al usuario. El administrador ve todas para poder reasignar.
    La misma consulta alimenta la página y el sondeo, para que no se contradigan.
    """
    pendientes = OrdenClinica.objects.exclude(estado='Finalizado').select_related(
        'paciente', 'tipo_examen', 'patologo'
    ).prefetch_related('muestras').order_by('-fecha_recepcion', '-id')
    if user.is_superuser:
        return pendientes
    return pendientes.filter(Q(patologo__isnull=True) | Q(patologo=user))


def acceso_denegado(request):
    return render(request, 'acceso_denegado.html', status=403)

def limpiar_rut(rut):
    """Limpia el RUT removiendo puntos, guiones y espacios para búsquedas estandarizadas."""
    if not rut:
        return ""
    return re.sub(r'[^0-9kK]', '', str(rut)).upper()


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def dashboard(request):
    query = request.GET.get('q', '').strip()
    
    queryset = OrdenClinica.objects.all()
    
    if query:
        query_limpio = limpiar_rut(query)
        filtro = (
            Q(paciente__rut__icontains=query) |
            Q(paciente__nombre_completo__icontains=query) |
            Q(paciente__nombre_social__icontains=query) |
            Q(numero_correlativo__icontains=query)
        )
        if query_limpio:
            filtro |= Q(paciente__rut__icontains=query_limpio)
        queryset = queryset.filter(filtro)

    # 1. TABLA DE CRÍTICOS
    examenes_criticos = queryset.filter(resultado_critico=True).order_by('-fecha_recepcion')[:2]

    # 2. TABLA PRINCIPAL
    examenes_principales = queryset.annotate(
        orden_estado=Case(
            When(estado='Ingresada', then=Value(1)),
            When(estado='En Evaluación', then=Value(2)),
            When(estado='Finalizado', then=Value(3)),
            default=Value(4),
            output_field=IntegerField(),
        )
    ).order_by('orden_estado', '-fecha_recepcion')

    paginator = Paginator(examenes_principales, 3) 
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # 👇 NUEVA LÓGICA DE ALERTAS KPI 👇
    # Calculamos la fecha límite (hace 15 días exactamente)
    fecha_limite = timezone.now().date() - timedelta(days=15)
    
    # Buscamos biopsias que NO estén finalizadas y que hayan entrado antes de esa fecha límite
    muestras_atrasadas = queryset.exclude(estado='Finalizado').filter(fecha_recepcion__lt=fecha_limite)
    cantidad_atrasadas = muestras_atrasadas.count()

    context = {
        'page_obj': page_obj,
        'query': query,
        'examenes_criticos': examenes_criticos,
        'cantidad_atrasadas': cantidad_atrasadas,  # Mandamos el número de atrasadas al HTML
    }
    return render(request, 'biopsias/dashboard.html', context)



@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def registrar_biopsia(request):
    if request.method == 'POST':
        # 1. Copia de datos para inyectar al médico
        datos_post = request.POST.copy()

        # 2. RESOLVER EL MÉDICO SOLICITANTE
        tipo_medico = datos_post.get('tipo_medico')
        
        if tipo_medico == 'nuevo':
            nuevo_nombre = datos_post.get('nuevo_medico_nombre', '').strip()
            nuevo_email = datos_post.get('nuevo_medico_email', '').strip()
            
            if nuevo_nombre:
                medico_obj, created = Medico.objects.get_or_create(
                    nombre=nuevo_nombre,
                    defaults={'email': nuevo_email if nuevo_email else None}
                )
                datos_post['medico_solicitante'] = medico_obj.id
        else:
            datos_post['medico_solicitante'] = datos_post.get('medico_existente')

        # 3. Formulario con datos reparados
        form = OrdenClinicaForm(datos_post)
        
        if form.is_valid():
            # Paciente, orden y muestras se guardan juntos o no se guarda nada
            with transaction.atomic():
                # Los datos del paciente se registran una sola vez por orden (Circular 21: nombre social)
                paciente, created = Paciente.objects.get_or_create(
                    rut=form.cleaned_data.get('rut'),
                    defaults={
                        'nombre_completo': form.cleaned_data.get('nombre_completo'),
                        'nombre_social': form.cleaned_data.get('paciente_nombre_social'),
                        'fecha_nacimiento': form.cleaned_data.get('fecha_nacimiento'),
                        'sexo': form.cleaned_data.get('sexo'),
                        'telefono': form.cleaned_data.get('telefono'),
                        'email': form.cleaned_data.get('email')
                    }
                )
                if not created:
                    paciente.nombre_completo = form.cleaned_data.get('nombre_completo')
                    paciente.nombre_social = form.cleaned_data.get('paciente_nombre_social')
                    paciente.fecha_nacimiento = form.cleaned_data.get('fecha_nacimiento')
                    paciente.sexo = form.cleaned_data.get('sexo')
                    paciente.telefono = form.cleaned_data.get('telefono')
                    paciente.email = form.cleaned_data.get('email')
                    paciente.save()

                correlativo = f"BIO-{uuid.uuid4().hex[:6].upper()}"
                while OrdenClinica.objects.filter(numero_correlativo=correlativo).exists():
                    correlativo = f"BIO-{uuid.uuid4().hex[:6].upper()}"

                examen = form.save(commit=False)
                examen.paciente = paciente
                examen.numero_correlativo = correlativo

                # Asignación automática: patólogo con menos casos en evaluación
                patologo_libre = patologos_activos().annotate(
                    carga_laboral=Count('examenes_asignados', filter=Q(examenes_asignados__estado='En Evaluación'))
                ).order_by('carga_laboral', 'id').first()

                if patologo_libre:
                    examen.patologo = patologo_libre
                    examen.estado = 'En Evaluación'
                    msg_auditoria = f"Se ingresó la orden {correlativo} con {examen.cantidad_muestras} muestra(s). Asignada automáticamente a Dr(a). {patologo_libre.last_name or patologo_libre.username} (balance de carga)."
                else:
                    examen.estado = 'Ingresada'
                    msg_auditoria = f"Se ingresó la orden {correlativo} con {examen.cantidad_muestras} muestra(s). Pendiente de asignación médica."

                examen.save()

                # Una Muestra por frasco, cada una con su token QR y su evento de recepción
                ip = obtener_ip(request)
                for muestra_fisica in examen.crear_muestras():
                    EventoCustodia.objects.create(
                        muestra=muestra_fisica,
                        tipo=EventoCustodia.Tipo.RECEPCION,
                        estado_anterior='',
                        estado_nuevo=muestra_fisica.estado,
                        usuario=request.user,
                        ip_origen=ip,
                        observacion='Ingreso de la orden en recepción.',
                    )

                Comentario.objects.create(
                    examen=examen,
                    user=request.user,
                    comentario=msg_auditoria,
                    tipo='Creación / Ingreso'
                )

            messages.success(request, f"Orden {correlativo} registrada con {examen.cantidad_muestras} muestra(s). Imprima las etiquetas QR.")
            return redirect('detalle_muestra', examen_id=examen.id)
        else:
            messages.error(request, "✕ La orden no se registró. Revise los campos marcados y asegúrese de asignar al Médico Solicitante.")
            
    else:
        form = OrdenClinicaForm()
    
    medicos = Medico.objects.all().order_by('nombre')
    return render(request, 'biopsias/nueva_biopsia.html', {'form': form, 'medicos': medicos})


@login_required
@user_passes_test(es_patologo, login_url=SIN_PERMISO)
def dashboard_patologo(request):
    query_historial = request.GET.get('q_historial', '').strip()
    
    # 1. POST: envío del informe por correo (el chat va por la API api_chat_examen)
    if request.method == 'POST':
        action = request.POST.get('action')
        examen_id = request.POST.get('examen_id')
        
        if examen_id:
            muestra = get_object_or_404(OrdenClinica, id=examen_id)

            if action == 'enviar_correo':
                # Buscar correo EXCLUSIVAMENTE del Médico Solicitante
                email_destino = None
                if muestra.medico_solicitante and muestra.medico_solicitante.email:
                    email_destino = muestra.medico_solicitante.email
                
                if email_destino:
                    try:
                        # Pasamos request para que WeasyPrint pueda leer la firma local
                        enviar_informe_por_correo(muestra, email_destino, request)
                        messages.success(request, f'✓ Informe {muestra.numero_correlativo} enviado a Dr(a). {muestra.medico_solicitante.nombre} ({email_destino}).')
                    except Exception as e:
                        messages.error(request, f'✕ Error al enviar el correo: {e}')
                else:
                    messages.error(request, f'✕ El Médico Solicitante de la muestra {muestra.numero_correlativo} no tiene un correo registrado o no existe.')

        return redirect('dashboard_patologo')

    # 2. BANDEJA SUPERIOR: Muestras Pendientes
    muestras_pendientes = list(ordenes_en_bandeja(request.user))
    # Se separan según el recorrido físico: solo las que tienen sus láminas entregadas se evalúan
    listas_diagnostico = [o for o in muestras_pendientes if o.lista_para_diagnostico]
    en_laboratorio = [o for o in muestras_pendientes if not o.lista_para_diagnostico]

    # 3. BANDEJA INFERIOR: Historial General
    historial_queryset = OrdenClinica.objects.all().order_by('-fecha_recepcion')
    
    if query_historial:
        query_limpio = limpiar_rut(query_historial)
        historial_queryset = historial_queryset.filter(
            Q(paciente__rut__icontains=query_historial) |
            Q(paciente__rut__icontains=query_limpio) |
            Q(paciente__nombre_completo__icontains=query_historial) |
            Q(numero_correlativo__icontains=query_historial)
        )

    # Configuración del paginador
    paginator = Paginator(historial_queryset, 5)
    page_number = request.GET.get('page') 
    historial_examenes = paginator.get_page(page_number)

    context = {
        'muestras_pendientes': muestras_pendientes,
        'listas_diagnostico': listas_diagnostico,
        'en_laboratorio': en_laboratorio,
        'historial_examenes': historial_examenes,
        'query_historial': query_historial,
        # Solo el administrador reasigna; el patólogo toma los casos sin responsable
        'patologos': patologos_activos().order_by('last_name', 'username') if request.user.is_superuser else None,
    }
    
    return render(request, 'biopsias/dashboard_patologo.html', context)


@login_required
@user_passes_test(es_patologo, login_url=SIN_PERMISO)
def asignar_patologo(request, examen_id):
    if request.method != 'POST':
        return redirect('dashboard_patologo')

    with transaction.atomic():
        # Bloqueo de la fila: si dos patólogos presionan "Tomar caso" a la vez, gana el primero
        muestra = get_object_or_404(OrdenClinica.objects.select_for_update(), id=examen_id)
        if muestra.estado == 'Finalizado':
            messages.error(request, f"La orden {muestra.numero_correlativo} ya está finalizada.")
            return redirect('dashboard_patologo')

        destino_id = request.POST.get('patologo_id')
        if destino_id and request.user.is_superuser:
            destino = patologos_activos().filter(id=destino_id).first()
            if not destino:
                messages.error(request, "El patólogo seleccionado no existe o no está activo.")
                return redirect('dashboard_patologo')
        elif muestra.patologo_id is None:
            destino = request.user
        else:
            messages.error(request, f"La orden {muestra.numero_correlativo} ya fue tomada por {nombre_usuario(muestra.patologo)}.")
            return redirect('dashboard_patologo')

        if muestra.patologo_id == destino.id:
            return redirect('dashboard_patologo')

        anterior = muestra.patologo
        muestra.patologo = destino
        if muestra.estado == 'Ingresada':
            muestra.estado = 'En Evaluación'
        muestra.save()

        if destino == request.user:
            texto = "Tomó el caso y se asignó como patólogo responsable."
        elif anterior:
            texto = f"Reasignó el caso de {nombre_usuario(anterior)} a {nombre_usuario(destino)}."
        else:
            texto = f"Asignó el caso a {nombre_usuario(destino)}."
        Comentario.objects.create(examen=muestra, user=request.user, comentario=texto, tipo='Asignación Médica')

    messages.success(request, f"Orden {muestra.numero_correlativo} asignada a {nombre_usuario(destino)}.")
    return redirect('dashboard_patologo')


def nombre_usuario(usuario):
    return usuario.get_full_name() or usuario.username


# --- DETALLE Y EVALUACIÓN ---
@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def detalle_muestra(request, examen_id):
    muestra = get_object_or_404(OrdenClinica, id=examen_id)
    comentarios = muestra.comentarios.all().order_by('-created_at')
    
    es_patologo_user = es_patologo(request.user)
    
    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'reabrir_informe' and request.user.is_superuser:
            motivo = request.POST.get('motivo_apertura', '').strip()
            if motivo:
                muestra.informe_cerrado = False
                muestra.estado = 'En Evaluación'
                muestra.save()
                
                Comentario.objects.create(
                    examen=muestra,
                    user=request.user,
                    comentario=f"INFORME REABIERTO POR ADMINISTRACIÓN.\nMotivo registrado: {motivo}",
                    tipo='Apertura Admin'
                )
                messages.success(request, "Informe desbloqueado y reabierto exitosamente. Registrado en cronología.")
            else:
                messages.error(request, "Debe ingresar obligatoriamente un motivo para reabrir el informe.")
            return redirect('detalle_muestra', examen_id=muestra.id)

        elif action == 'agregar_comentario':
            texto = request.POST.get('comentario', '').strip()
            if texto:
                Comentario.objects.create(
                    examen=muestra,
                    user=request.user,
                    comentario=texto,
                    tipo='Nota interna'
                )
                messages.success(request, "Comentario agregado a la cadena de custodia.")
            return redirect('detalle_muestra', examen_id=muestra.id)
            
        elif es_patologo_user and action == 'actualizar_diagnostico':
            if muestra.informe_cerrado and not request.user.is_superuser:
                messages.error(request, "El informe está cerrado y bloqueado por seguridad.")
                return redirect('detalle_muestra', examen_id=muestra.id)

            nuevo_estado = request.POST.get('estado')
            nota_medica = request.POST.get('nota', '').strip()
            es_critico = request.POST.get('resultado_critico') == 'True'
            pin_ingresado = request.POST.get('pin_firma', '')

            # Sin las láminas no hay material que diagnosticar: no se registra diagnóstico ni se emite
            if not muestra.lista_para_diagnostico:
                faltan = ', '.join(f"{m.codigo} ({m.get_estado_display().lower()})" for m in muestra.muestras_pendientes_laboratorio)
                messages.error(request, f"❌ Aún no se puede registrar el diagnóstico: faltan las láminas de {faltan or 'la orden'}. "
                                        "El texto se mantiene en pantalla, pero no se guardó.")
                borrador = {'nota': nota_medica, 'estado': nuevo_estado, 'critico': es_critico, 'motivo': 'laminas'}
                return render(request, 'biopsias/detalle_muestra.html',
                              contexto_detalle(request, muestra, comentarios, es_patologo_user, borrador))

            if nuevo_estado == 'Finalizado' and muestra.estado != 'Finalizado':
                error_pin = None
                if not request.user.pin_firma:
                    error_pin = "❌ Debe configurar su PIN de Firma Digital en 'Mi Perfil' antes de emitir un informe."
                elif not request.user.verificar_pin(pin_ingresado):
                    error_pin = "❌ PIN de Firma Digital incorrecto. El informe no se emitió; su texto se mantiene para que vuelva a intentarlo."
                if error_pin:
                    # Sin redirección: la página se vuelve a mostrar con lo que el patólogo escribió,
                    # para que un PIN mal digitado no le haga perder el informe
                    messages.error(request, error_pin)
                    borrador = {'nota': nota_medica, 'estado': nuevo_estado, 'critico': es_critico, 'motivo': 'pin'}
                    return render(request, 'biopsias/detalle_muestra.html',
                                  contexto_detalle(request, muestra, comentarios, es_patologo_user, borrador))

            # La nota y la marca de crítico se guardan antes de emitir, para que queden en el PDF
            if es_critico != muestra.resultado_critico:
                muestra.resultado_critico = es_critico
                muestra.save()
                msg_critico = "ALERTA: Se marcó la muestra como RESULTADO CRÍTICO / URGENTE." if es_critico else "Se retiró la marca de resultado crítico."
                Comentario.objects.create(examen=muestra, user=request.user, comentario=msg_critico, tipo='Alerta Médica')

            # Quien evalúa un caso sin responsable queda asignado a él
            if muestra.patologo_id is None and request.user.groups.filter(name=GRUPO_PATOLOGO).exists():
                muestra.patologo = request.user
                muestra.save()
                Comentario.objects.create(
                    examen=muestra, user=request.user, tipo='Asignación Médica',
                    comentario="Tomó el caso al registrar la evaluación y quedó como patólogo responsable.",
                )

            if nota_medica:
                Comentario.objects.create(
                    examen=muestra, user=request.user,
                    comentario=nota_medica, tipo='Diagnóstico / Nota'
                )

            if nuevo_estado and nuevo_estado != muestra.estado:
                estado_anterior = muestra.estado
                with transaction.atomic():
                    muestra.estado = nuevo_estado
                    if nuevo_estado == 'Finalizado':
                        muestra.informe_cerrado = True
                        muestra.fecha_entrega = timezone.localdate()
                    muestra.save()
                    Comentario.objects.create(
                        examen=muestra, user=request.user,
                        comentario=f"Cambio de estado: de '{estado_anterior}' a '{nuevo_estado}'",
                        tipo='Cambio de estado'
                    )
                    if nuevo_estado == 'Finalizado':
                        # PDF generado en el servidor y huella SHA-256 sobre sus bytes (RD-02, IG-05)
                        informe = emitir_informe(muestra, request.user, request)
                        Comentario.objects.create(
                            examen=muestra, user=request.user,
                            comentario=f"Informe emitido versión {informe.version}. SHA-256: {informe.hash_sha256}",
                            tipo='Emisión de informe'
                        )

            messages.success(request, "Diagnóstico e información guardados correctamente en la trazabilidad.")
            return redirect('detalle_muestra', examen_id=muestra.id)

    return render(request, 'biopsias/detalle_muestra.html',
                  contexto_detalle(request, muestra, comentarios, es_patologo_user))


def contexto_detalle(request, muestra, comentarios, es_patologo_user, borrador=None):
    """Contexto de la ficha de la orden. 'borrador' trae lo escrito cuando la firma falla."""
    return {
        'muestra': muestra,
        'comentarios': comentarios,
        'es_patologo': es_patologo_user,
        'muestras_fisicas': muestra.muestras.prefetch_related('eventos__usuario'),
        'informes': muestra.informes.select_related('emitido_por'),
        'borrador': borrador,
        'estado_formulario': borrador['estado'] if borrador else muestra.estado,
        'critico_formulario': borrador['critico'] if borrador else muestra.resultado_critico,
        'lista_para_diagnostico': muestra.lista_para_diagnostico,
        'muestras_listas': muestra.muestras_listas,
        'pendientes_laboratorio': muestra.muestras_pendientes_laboratorio,
    }


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def generar_informe_pdf(request, examen_id):
    """
    Con informe emitido: entrega el PDF guardado, el mismo cuya huella está registrada.
    Sin informe emitido: muestra una vista previa marcada como borrador.
    """
    muestra = get_object_or_404(OrdenClinica, id=examen_id)
    informe = muestra.informe_vigente
    if informe:
        return FileResponse(
            informe.archivo.open('rb'),
            content_type='application/pdf',
            filename=f"Informe_{muestra.numero_correlativo}_v{informe.version}.pdf",
        )
    diagnosticos = muestra.comentarios.filter(tipo='Diagnóstico / Nota').order_by('created_at')
    return render(request, 'biopsias/informe_pdf.html', {
        'muestra': muestra,
        'diagnosticos': diagnosticos,
        'informe': None,
        'modo_pdf': False,
    })


# --- FICHAS CLÍNICAS ---
@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def lista_pacientes(request):
    query = request.GET.get('q', '').strip()
    pacientes = Paciente.objects.all().order_by('-created_at')
    if query:
        query_limpio = limpiar_rut(query)
        pacientes = pacientes.filter(
            Q(rut__icontains=query) | Q(rut__icontains=query_limpio) | Q(nombre_completo__icontains=query)
        )
    pacientes = pacientes.annotate(total_biopsias=Count('examenes'))
    return render(request, 'biopsias/lista_pacientes.html', {'pacientes': pacientes, 'query': query})


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def detalle_paciente(request, paciente_id):
    paciente = get_object_or_404(Paciente, id=paciente_id)
    examenes = paciente.examenes.all().order_by('-fecha_recepcion')
    return render(request, 'biopsias/detalle_paciente.html', {'paciente': paciente, 'examenes': examenes})


# --- HISTORIAL Y ESTADÍSTICAS ---
@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def historial_filtrado(request):
    examenes = OrdenClinica.objects.all().order_by('-fecha_recepcion')
    q = request.GET.get('q', '').strip()
    fecha_inicio = request.GET.get('fecha_inicio', '')
    fecha_fin = request.GET.get('fecha_fin', '')
    estado = request.GET.get('estado', '')
    tipo_examen_id = request.GET.get('tipo_examen', '')

    if q:
        q_limpio = limpiar_rut(q)
        examenes = examenes.filter(
            Q(paciente__rut__icontains=q) | Q(paciente__rut__icontains=q_limpio) |
            Q(paciente__nombre_completo__icontains=q) | Q(numero_correlativo__icontains=q)
        )
    if fecha_inicio: examenes = examenes.filter(fecha_recepcion__gte=fecha_inicio)
    if fecha_fin: examenes = examenes.filter(fecha_recepcion__lte=fecha_fin)
    if estado: examenes = examenes.filter(estado=estado)
    if tipo_examen_id: examenes = examenes.filter(tipo_examen_id=tipo_examen_id)

    tipos_examen = TipoExamen.objects.filter(activo=True)
    return render(request, 'biopsias/historial_filtrado.html', {
        'examenes': examenes, 'tipos_examen': tipos_examen, 'q': q, 
        'fecha_inicio': fecha_inicio, 'fecha_fin': fecha_fin,
        'estado_sel': estado, 'tipo_sel': tipo_examen_id,
    })


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def dashboard_estadisticas(request):
    total_biopsias = OrdenClinica.objects.count()
    total_finalizadas = OrdenClinica.objects.filter(estado='Finalizado').count()
    total_criticos = OrdenClinica.objects.filter(resultado_critico=True).count()
    total_pendientes = OrdenClinica.objects.exclude(estado='Finalizado').count()

    porcentaje_criticos = round((total_criticos / total_biopsias * 100), 1) if total_biopsias > 0 else 0
    porcentaje_normales = 100 - porcentaje_criticos

    patologos_stats = User.objects.filter(groups__name='Patólogo').annotate(
        total_asignadas=Count('examenes_asignados')
    ).values('username', 'total_asignadas')

    examenes_por_tipo = TipoExamen.objects.annotate(total=Count("ordenclinica")).values('nombre', 'total')

    biopsias_mensuales = OrdenClinica.objects.annotate(mes=TruncMonth('fecha_recepcion')).values('mes').annotate(total=Count('id')).order_by('mes')
    labels_meses = [b['mes'].strftime('%B %Y') for b in biopsias_mensuales if b['mes']]
    data_meses = [b['total'] for b in biopsias_mensuales if b['mes']]

    # IG-04: discrepancias de identificación por cada mil muestras
    total_muestras = Muestra.objects.count()
    total_discrepancias = EventoCustodia.objects.filter(tipo=EventoCustodia.Tipo.DISCREPANCIA).count()
    tasa_discrepancias = round(total_discrepancias / total_muestras * 1000, 1) if total_muestras else 0

    finalizados = OrdenClinica.objects.filter(estado='Finalizado', fecha_entrega__isnull=False)
    dias_tat = [(ex.fecha_entrega - ex.fecha_recepcion).days for ex in finalizados if (ex.fecha_entrega - ex.fecha_recepcion).days >= 0]
    tat_promedio_dias = round(sum(dias_tat) / len(dias_tat), 1) if dias_tat else "N/A"

    return render(request, 'biopsias/estadisticas.html', {
        'total_biopsias': total_biopsias, 'total_finalizadas': total_finalizadas,
        'total_criticos': total_criticos, 'total_pendientes': total_pendientes,
        'tat_promedio_dias': tat_promedio_dias,
        'labels_patologos': [p['username'] for p in patologos_stats], 'data_patologos': [p['total_asignadas'] for p in patologos_stats],
        'labels_tipos': [e['nombre'] for e in examenes_por_tipo], 'data_tipos': [e['total'] for e in examenes_por_tipo],
        'porcentaje_criticos': porcentaje_criticos, 'porcentaje_normales': porcentaje_normales,
        'labels_meses': labels_meses, 'data_meses': data_meses,
        'total_muestras': total_muestras, 'total_discrepancias': total_discrepancias,
        'tasa_discrepancias': tasa_discrepancias,
    })


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def exportar_excel(request):
    response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    filename = f"Reporte_Biopsias_Biogest_{timezone.now().strftime('%Y%m%d_%H%M')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    writer = csv.writer(response, delimiter=';')
    writer.writerow(['Correlativo', 'RUT Paciente', 'Nombre Paciente', 'Fecha Recepción', 'Estado', 'Patólogo Asignado', 'Resultado Crítico'])

    examenes = OrdenClinica.objects.all().order_by('-fecha_recepcion')
    for ex in examenes:
        writer.writerow([
            ex.numero_correlativo, ex.paciente.rut, ex.paciente.nombre_completo,
            ex.fecha_recepcion.strftime('%d/%m/%Y'), ex.estado, 
            ex.patologo.username if ex.patologo else 'No asignado', 'SÍ' if ex.resultado_critico else 'NO'
        ])
    return response


# --- PLANTILLAS PATÓLOGO ---
@login_required
@user_passes_test(es_patologo, login_url=SIN_PERMISO)
def gestion_plantillas(request):
    if request.method == 'POST':
        action = request.POST.get('action')

        # 1. CREAR PLANTILLA
        if action == 'crear':
            titulo = request.POST.get('titulo', '').strip()
            tipo_examen_id = request.POST.get('tipo_examen')
            texto = request.POST.get('texto_predefinido', '').strip()
            
            if titulo and tipo_examen_id and texto:
                PlantillaPatologo.objects.create(
                    patologo=request.user,
                    tipo_examen_id=tipo_examen_id,
                    titulo=titulo,
                    texto_predefinido=texto
                )

        # 2. EDITAR PLANTILLA
        elif action == 'editar':
            plantilla_id = request.POST.get('plantilla_id')
            plantilla = get_object_or_404(PlantillaPatologo, id=plantilla_id, patologo=request.user)
            
            plantilla.titulo = request.POST.get('titulo', '').strip()
            plantilla.tipo_examen_id = request.POST.get('tipo_examen')
            plantilla.texto_predefinido = request.POST.get('texto_predefinido', '').strip()
            plantilla.save()

        # 3. ELIMINAR PLANTILLA
        elif action == 'eliminar':
            plantilla_id = request.POST.get('plantilla_id')
            plantilla = get_object_or_404(PlantillaPatologo, id=plantilla_id, patologo=request.user)
            plantilla.delete()

        return redirect('gestion_plantillas')

    plantillas = PlantillaPatologo.objects.filter(patologo=request.user).select_related('tipo_examen').order_by('-id')
    tipos_examen = TipoExamen.objects.all()

    return render(request, 'biopsias/mis_plantillas.html', {
        'plantillas': plantillas,
        'tipos_examen': tipos_examen,
    })


# --- ENDPOINTS AJAX / API ---
@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def buscar_paciente_por_rut(request, rut):
    rut_limpio = limpiar_rut(rut)
    try:
        paciente = Paciente.objects.filter(Q(rut=rut) | Q(rut=rut_limpio)).first()
        if paciente:
            return JsonResponse({
                'encontrado': True,
                'nombre_completo': paciente.nombre_completo,
                'nombre_social': paciente.nombre_social,
                'fecha_nacimiento': paciente.fecha_nacimiento.strftime('%Y-%m-%d') if paciente.fecha_nacimiento else '',
                'sexo': paciente.sexo,
                'telefono': paciente.telefono,
                'email': paciente.email
            })
    except Exception:
        pass
        
    return JsonResponse({'encontrado': False})


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def api_check_pendientes(request):
    if es_patologo(request.user):
        # 'lista' permite que la bandeja mueva la tarjeta cuando el laboratorio entrega las láminas
        return JsonResponse({'muestras': [
            {'id': o.id, 'alerta_chat': o.alerta_chat_patologo, 'lista': o.lista_para_diagnostico}
            for o in ordenes_en_bandeja(request.user)
        ]})
    elif es_laboratorio(request.user):
        muestras = OrdenClinica.objects.exclude(estado='Finalizado').values('id', 'alerta_chat_laboratorio')
        return JsonResponse({'muestras': [{'id': m['id'], 'alerta_chat': m['alerta_chat_laboratorio']} for m in muestras]})
    return JsonResponse({'muestras': []})


def lado_del_chat(request):
    """
    Lado desde el que escribe o lee el usuario. Lo define su grupo; el administrador,
    que no pertenece a ninguno, usa el lado del panel desde el que abrió el chat.
    """
    grupos = set(request.user.groups.values_list('name', flat=True))
    if GRUPO_PATOLOGO in grupos:
        return 'patologia'
    if GRUPO_LABORATORIO in grupos:
        return 'laboratorio'
    return 'laboratorio' if request.POST.get('lado') == 'laboratorio' else 'patologia'


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def api_chat_examen(request, examen_id):
    """
    Chat interno entre laboratorio y patología, por orden.
    GET devuelve los mensajes; POST con 'mensaje' agrega uno y POST con action=marcar_leido
    apaga la alerta del lado de quien lee. El texto se devuelve tal cual y el navegador
    lo inserta como texto, nunca como HTML.
    """
    muestra = get_object_or_404(OrdenClinica, id=examen_id)
    es_lab = lado_del_chat(request) == 'laboratorio'

    if request.method == 'POST':
        if request.POST.get('action') == 'marcar_leido':
            campo = 'alerta_chat_laboratorio' if es_lab else 'alerta_chat_patologo'
            OrdenClinica.objects.filter(id=muestra.id).update(**{campo: False})
            return JsonResponse({'status': 'ok'})

        mensaje_texto = (request.POST.get('mensaje') or '').strip()
        if not mensaje_texto:
            return JsonResponse({'status': 'error', 'error': 'El mensaje está vacío.'}, status=400)
        if len(mensaje_texto) > LARGO_MAXIMO_CHAT:
            return JsonResponse({'status': 'error', 'error': f'El mensaje supera los {LARGO_MAXIMO_CHAT} caracteres.'}, status=400)
        if muestra.estado == 'Finalizado':
            return JsonResponse({'status': 'error', 'error': 'La orden está finalizada; el chat quedó cerrado.'}, status=400)

        Comentario.objects.create(examen=muestra, user=request.user, comentario=mensaje_texto, tipo='Chat Interno')
        # La alerta se enciende del lado contrario al de quien escribe
        if es_lab:
            cambios = {'alerta_chat_patologo': True, 'alerta_chat_laboratorio': False}
        else:
            cambios = {'alerta_chat_laboratorio': True, 'alerta_chat_patologo': False}
        OrdenClinica.objects.filter(id=muestra.id).update(**cambios)
        return JsonResponse({'status': 'ok'}, status=201)

    mensajes_db = muestra.comentarios.filter(tipo='Chat Interno').select_related('user').order_by('created_at', 'id')
    data = [{
        'id': msg.id,
        'texto': msg.comentario,
        'usuario': nombre_usuario(msg.user),
        'fecha': timezone.localtime(msg.created_at).strftime('%d/%m %H:%M'),
        'es_mio': msg.user_id == request.user.id,
    } for msg in mensajes_db]

    return JsonResponse({'mensajes': data, 'cerrado': muestra.estado == 'Finalizado'})


@login_required
@user_passes_test(es_patologo, login_url=SIN_PERMISO)
def api_obtener_plantillas(request, tipo_examen_id):
    plantillas = PlantillaPatologo.objects.filter(patologo=request.user, tipo_examen_id=tipo_examen_id).values('id', 'titulo', 'texto_predefinido')
    return JsonResponse({'plantillas': list(plantillas)})


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def etiqueta_frasco(request, examen_id):
    """Una etiqueta por frasco. El QR lleva solo el token opaco; la etiqueta no muestra nombre ni RUT (RD-01)."""
    orden = get_object_or_404(OrdenClinica, id=examen_id)
    if not orden.muestras.exists():
        orden.crear_muestras()
    etiquetas = [{'muestra': m, 'qr': qr_svg(m.token_qr)} for m in orden.muestras.all()]
    # Segundo identificador sin exponer la identidad completa: iniciales y RUT enmascarado
    iniciales = ''.join(p[0] for p in orden.paciente.nombre_preferente.split() if p).upper()
    # Tamaño de la etiqueta en mm (ancho, alto). Se ajusta en settings según el rollo de la impresora térmica.
    ancho, alto = getattr(settings, 'ETIQUETA_QR_MM', (50, 25))
    return render(request, 'biopsias/etiqueta_qr.html', {
        'orden': orden,
        'etiquetas': etiquetas,
        'iniciales': '.'.join(iniciales) + '.' if iniciales else '',
        'rut_visible': rut_enmascarado(orden.paciente.rut),
        'ancho_mm': ancho,
        'alto_mm': alto,
    })


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def imprimir_consentimiento(request, paciente_id):
    paciente = get_object_or_404(Paciente, id=paciente_id)
    
    # Renderizamos el HTML con los datos del paciente
    html_string = render_to_string('biopsias/pdf/consentimiento_pdf.html', {'paciente': paciente})
    
    # Generamos el PDF con WeasyPrint
    HTML = cargar_weasyprint()
    html = HTML(string=html_string, base_url=request.build_absolute_uri())
    pdf = html.write_pdf()
    
    response = HttpResponse(pdf, content_type='application/pdf')
    # Usamos 'inline' para que se abra en el navegador e imprimirlo rápido
    response['Content-Disposition'] = f'inline; filename="Consentimiento_Ley21719_{paciente.rut}.pdf"'
    return response


# --- CADENA DE CUSTODIA POR LECTURA QR ---
E = Muestra.Estado
ACCIONES_CUSTODIA = {
    # acción: (tipo de evento, estados desde los que se permite, estado resultante, etiqueta)
    'verificar': (EventoCustodia.Tipo.VERIFICACION, {E.INGRESADA}, E.VERIFICADA, 'Verificar frasco contra la orden (recepción)'),
    'macroscopia': (EventoCustodia.Tipo.TRASPASO, {E.VERIFICADA}, E.MACROSCOPIA, 'Entregar a macroscopía'),
    'procesamiento': (EventoCustodia.Tipo.TRASPASO, {E.MACROSCOPIA}, E.PROCESAMIENTO, 'Pasar a procesamiento histológico'),
    'patologo': (EventoCustodia.Tipo.TRASPASO, {E.PROCESAMIENTO}, E.DIAGNOSTICO, 'Entregar láminas al patólogo'),
    'archivar': (EventoCustodia.Tipo.TRASPASO, {E.DIAGNOSTICO}, E.ARCHIVADA, 'Archivar bloques y láminas'),
    'discrepancia': (EventoCustodia.Tipo.DISCREPANCIA, set(E) - {E.ARCHIVADA, E.RETENIDA}, E.RETENIDA, 'Registrar discrepancia de identificación'),
    'resolver': (EventoCustodia.Tipo.RESOLUCION, {E.RETENIDA}, None, 'Resolver discrepancia'),
}


def registrar_evento(muestra, accion, usuario, request, observacion=''):
    """Aplica una acción de custodia validando la transición. Devuelve el evento creado."""
    tipo, desde, hacia, etiqueta = ACCIONES_CUSTODIA[accion]
    if muestra.estado not in desde:
        raise ValueError(f"No se puede '{etiqueta.lower()}' una muestra en estado '{muestra.get_estado_display()}'.")
    if accion in ('discrepancia', 'resolver') and not observacion:
        raise ValueError("Debe describir la discrepancia o cómo se resolvió.")
    if accion == 'resolver':
        ultima = muestra.eventos.filter(tipo=EventoCustodia.Tipo.DISCREPANCIA).order_by('-fecha_hora').first()
        hacia = ultima.estado_anterior if ultima and ultima.estado_anterior else E.INGRESADA
    with transaction.atomic():
        evento = EventoCustodia.objects.create(
            muestra=muestra, tipo=tipo, estado_anterior=muestra.estado, estado_nuevo=hacia,
            usuario=usuario, ip_origen=obtener_ip(request), observacion=observacion,
        )
        muestra.estado = hacia
        muestra.save()
    return evento


@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def custodia_escanear(request):
    """
    El lector óptico escribe el token del QR en el campo y envía con Enter.
    La pantalla muestra la orden con el RUT enmascarado para cotejar con el papel.
    """
    token = (request.POST.get('token') or request.GET.get('token') or '').strip().upper()
    muestra = Muestra.objects.select_related('orden__paciente', 'orden__tipo_examen').filter(token_qr=token).first() if token else None

    if request.method == 'POST' and muestra:
        accion = request.POST.get('accion', '')
        observacion = request.POST.get('observacion', '').strip()
        orden_esperada = request.POST.get('orden_esperada', '').strip().upper()
        if accion not in ACCIONES_CUSTODIA:
            messages.error(request, "Acción no válida.")
        else:
            try:
                # Si al verificar se indica la orden en papel y no coincide, se registra como discrepancia (IG-04)
                if accion == 'verificar' and orden_esperada and orden_esperada != muestra.orden.numero_correlativo:
                    observacion = (f"El frasco escaneado pertenece a la orden {muestra.orden.numero_correlativo}, "
                                   f"pero la orden en papel es {orden_esperada}. {observacion}").strip()
                    registrar_evento(muestra, 'discrepancia', request.user, request, observacion)
                    messages.error(request, f"Discrepancia registrada: el frasco {muestra.codigo} no corresponde a la orden {orden_esperada}. Muestra retenida.")
                else:
                    evento = registrar_evento(muestra, accion, request.user, request, observacion)
                    messages.success(request, f"{muestra.codigo}: {evento.get_tipo_display()} registrado ({evento.fecha_hora:%d/%m/%Y %H:%M:%S}).")
            except ValueError as error:
                messages.error(request, str(error))
        return redirect(f"{request.path}?token={muestra.token_qr}")

    if token and not muestra:
        messages.error(request, "El código leído no corresponde a ninguna muestra registrada.")

    acciones = []
    if muestra:
        acciones = [(clave, datos[3]) for clave, datos in ACCIONES_CUSTODIA.items() if muestra.estado in datos[1]]

    return render(request, 'biopsias/custodia.html', {
        'token': token,
        'muestra': muestra,
        'rut_visible': rut_enmascarado(muestra.orden.paciente.rut) if muestra else '',
        'acciones': acciones,
        'eventos': muestra.eventos.select_related('usuario')[:20] if muestra else [],
        'ultimos_eventos': EventoCustodia.objects.select_related('muestra', 'usuario')[:10] if not muestra else [],
    })


# --- VERIFICACIÓN DE INFORMES ---
@login_required
@user_passes_test(es_personal_autorizado, login_url=SIN_PERMISO)
def verificar_informe(request):
    """
    Comprueba que un PDF corresponde, byte por byte, a un informe emitido por Biogest.
    Se puede subir el archivo o ingresar el código de verificación impreso en el informe.
    """
    resultado = None
    if request.method == 'POST' and request.FILES.get('archivo'):
        contenido = request.FILES['archivo'].read()
        huella = sha256_de_bytes(contenido)
        informe = Informe.objects.select_related('orden', 'emitido_por').filter(hash_sha256=huella).first()
        vigente = informe.orden.informe_vigente if informe else None
        resultado = {'modo': 'archivo', 'valido': informe is not None, 'informe': informe, 'huella': huella,
                     'es_vigente': bool(vigente and vigente.pk == informe.pk)}
    elif request.GET.get('codigo'):
        try:
            codigo = uuid.UUID(request.GET['codigo'].strip())
        except ValueError:
            codigo = None
        informe = Informe.objects.select_related('orden', 'emitido_por').filter(codigo_verificacion=codigo).first() if codigo else None
        if informe:
            integro, huella = verificar_integridad(informe)
            vigente = informe.orden.informe_vigente
            resultado = {'modo': 'codigo', 'valido': integro, 'informe': informe, 'huella': huella,
                         'es_vigente': bool(vigente and vigente.pk == informe.pk)}
        else:
            resultado = {'modo': 'codigo', 'valido': False, 'informe': None}
    return render(request, 'biopsias/verificar_informe.html', {'resultado': resultado})

