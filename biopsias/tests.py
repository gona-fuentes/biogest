"""
Pruebas automatizadas de Biogest.

Cada clase corresponde a un grupo del plan de pruebas (sección V del informe).
Se ejecutan con:  python manage.py test
Todas usan datos sintéticos creados en la propia prueba (Ley 19.628 / 21.719).
"""
import hashlib
import shutil
import tempfile
from datetime import date

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from usuarios.forms import PerfilPatologoForm
from usuarios.models import Laboratorio

from .forms import OrdenClinicaForm
from .models import (
    EventoCustodia, Informe, Medico, Muestra, OrdenClinica, Paciente,
    RegistroAcceso, TipoExamen,
)

User = get_user_model()
MEDIA_TEMPORAL = tempfile.mkdtemp(prefix='biogest_test_media_')

RUT_VALIDO = '11.111.111-1'
RUT_VALIDO_K = '10.000.013-K'


def crear_usuario(username, grupo=None, **extra):
    usuario = User.objects.create_user(username=username, password='Clave-Segura-2026', **extra)
    if grupo:
        usuario.groups.add(Group.objects.get_or_create(name=grupo)[0])
    return usuario


class DatosBase(TestCase):
    """Datos sintéticos comunes: un laboratorio, un tipo de examen, un médico y usuarios por rol."""

    @classmethod
    def setUpTestData(cls):
        cls.lab = Laboratorio.objects.create(nombre='Lab Sintético', rut='76.000.000-0')
        cls.tipo = TipoExamen.objects.create(nombre='Biopsia cervical')
        cls.medico = Medico.objects.create(nombre='Dra. Prueba', email='medico@ejemplo.cl')
        cls.tecnologo = crear_usuario('tm_lab', 'Laboratorio')
        cls.patologo = crear_usuario('pat_1', 'Patólogo', first_name='Ana', last_name='Rojas')
        cls.patologo.establecer_pin('4321')
        cls.patologo.save()
        cls.sin_rol = crear_usuario('sin_rol')

    def datos_formulario(self, **cambios):
        datos = {
            'rut': RUT_VALIDO, 'nombre_completo': 'Paciente Sintética Uno',
            'paciente_nombre_social': '', 'fecha_nacimiento': '01/02/1990', 'sexo': 'F',
            'telefono': '+56900000000', 'email': 'paciente@ejemplo.cl',
            'tipo_examen': self.tipo.id, 'medico_existente': self.medico.id, 'tipo_medico': 'existente',
            'laboratorio': self.lab.id, 'fecha_toma': '20/10/2026', 'fecha_recepcion': '21/10/2026',
            'cantidad_muestras': 3, 'numero_fragmentos': 4,
        }
        datos.update(cambios)
        return datos

    def crear_orden(self, cantidad=2, **extra):
        paciente = Paciente.objects.create(rut='22.222.222-2', nombre_completo='Paciente Sintética Dos')
        orden = OrdenClinica.objects.create(
            numero_correlativo=extra.pop('correlativo', 'BIO-TEST01'), paciente=paciente,
            medico_solicitante=self.medico, tipo_examen=self.tipo, laboratorio=self.lab,
            fecha_toma=date(2026, 10, 20), fecha_recepcion=date(2026, 10, 21),
            cantidad_muestras=cantidad, numero_fragmentos=1, estado='En Evaluación',
            patologo=extra.pop('patologo', self.patologo), **extra,
        )
        orden.crear_muestras()
        return orden

    def entregar_laminas(self, orden):
        """Deja todas las muestras de la orden con sus láminas entregadas al patólogo."""
        orden.muestras.update(estado=Muestra.Estado.DIAGNOSTICO)
        return orden


# --- CP-01 a CP-05: validaciones de ingreso -------------------------------------------
class ValidacionesIngresoTests(DatosBase):

    def formulario(self, **cambios):
        datos = self.datos_formulario(**cambios)
        datos['medico_solicitante'] = self.medico.id
        return OrdenClinicaForm(datos)

    def test_rut_valido_modulo_11(self):
        self.assertTrue(self.formulario().is_valid())

    def test_rut_valido_con_digito_k(self):
        self.assertTrue(self.formulario(rut=RUT_VALIDO_K).is_valid())

    def test_rut_con_digito_verificador_incorrecto_se_rechaza(self):
        form = self.formulario(rut='11.111.111-2')
        self.assertFalse(form.is_valid())
        self.assertIn('rut', form.errors)

    def test_cantidad_de_muestras_cero_o_negativa_se_rechaza(self):
        for valor in (0, -1):
            form = self.formulario(cantidad_muestras=valor)
            self.assertFalse(form.is_valid(), valor)
            self.assertIn('cantidad_muestras', form.errors)

    def test_fecha_en_formato_dd_mm_aaaa(self):
        form = self.formulario(fecha_toma='20/10/2026')
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['fecha_toma'], date(2026, 10, 20))


# --- CP-06 a CP-10: registro de orden con varias muestras ------------------------------
@override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
class RegistroOrdenTests(DatosBase):

    def setUp(self):
        self.client.force_login(self.tecnologo)
        self.respuesta = self.client.post(reverse('registrar_biopsia'), self.datos_formulario(), REMOTE_ADDR='10.0.0.5')
        self.orden = OrdenClinica.objects.get()

    def test_una_orden_con_tres_muestras_y_datos_del_paciente_una_sola_vez(self):
        self.assertEqual(Paciente.objects.filter(rut=RUT_VALIDO).count(), 1)
        self.assertEqual(self.orden.muestras.count(), 3)
        self.assertEqual(
            list(self.orden.muestras.values_list('codigo', flat=True)),
            [f"{self.orden.numero_correlativo}-0{n}" for n in (1, 2, 3)],
        )

    def test_cada_muestra_tiene_token_qr_distinto_y_no_predecible(self):
        tokens = list(self.orden.muestras.values_list('token_qr', flat=True))
        self.assertEqual(len(set(tokens)), 3)
        for token in tokens:
            self.assertEqual(len(token), 32)
            self.assertNotIn(self.orden.numero_correlativo, token)

    def test_cada_muestra_queda_con_evento_de_recepcion_con_usuario_e_ip(self):
        eventos = EventoCustodia.objects.filter(tipo=EventoCustodia.Tipo.RECEPCION)
        self.assertEqual(eventos.count(), 3)
        for evento in eventos:
            self.assertEqual(evento.usuario, self.tecnologo)
            self.assertEqual(evento.ip_origen, '10.0.0.5')

    def test_asignacion_automatica_encuentra_al_patologo(self):
        # Corrige el error previo: el grupo se buscaba como 'Patologo' sin tilde
        self.assertEqual(self.orden.patologo, self.patologo)
        self.assertEqual(self.orden.estado, 'En Evaluación')

    def test_historial_registra_usuario_e_ip(self):
        registro = self.orden.history.latest()
        self.assertEqual(registro.history_user, self.tecnologo)
        self.assertEqual(registro.ip_origen, '10.0.0.5')
        self.assertIsNotNone(registro.history_date.microsecond)


# --- CP-11 a CP-16: cadena de custodia ------------------------------------------------
class CadenaCustodiaTests(DatosBase):

    def setUp(self):
        self.orden = self.crear_orden(cantidad=1)
        self.muestra = self.orden.muestras.get()
        self.client.force_login(self.tecnologo)
        self.url = reverse('custodia_escanear')

    def accion(self, accion, **extra):
        datos = {'token': self.muestra.token_qr, 'accion': accion}
        datos.update(extra)
        self.client.post(self.url, datos)
        self.muestra.refresh_from_db()

    def test_recorrido_completo_de_la_muestra(self):
        for accion, estado in [
            ('verificar', Muestra.Estado.VERIFICADA), ('macroscopia', Muestra.Estado.MACROSCOPIA),
            ('procesamiento', Muestra.Estado.PROCESAMIENTO), ('patologo', Muestra.Estado.DIAGNOSTICO),
            ('archivar', Muestra.Estado.ARCHIVADA),
        ]:
            self.accion(accion)
            self.assertEqual(self.muestra.estado, estado)
        self.assertEqual(self.muestra.eventos.count(), 5)

    def test_no_permite_saltarse_etapas(self):
        self.accion('patologo')  # desde INGRESADA no se puede entregar al patólogo
        self.assertEqual(self.muestra.estado, Muestra.Estado.INGRESADA)
        self.assertEqual(self.muestra.eventos.count(), 0)

    def test_orden_en_papel_distinta_registra_discrepancia_y_retiene(self):
        self.accion('verificar', orden_esperada='BIO-OTRA99')
        self.assertEqual(self.muestra.estado, Muestra.Estado.RETENIDA)
        evento = self.muestra.eventos.get()
        self.assertEqual(evento.tipo, EventoCustodia.Tipo.DISCREPANCIA)
        self.assertIn('BIO-OTRA99', evento.observacion)

    def test_resolver_discrepancia_devuelve_al_estado_previo(self):
        self.accion('discrepancia', observacion='Rótulo ilegible')
        self.accion('resolver', observacion='Se confirmó identidad con el Policlínico')
        self.assertEqual(self.muestra.estado, Muestra.Estado.INGRESADA)

    def test_evento_de_custodia_no_se_puede_modificar_ni_borrar(self):
        self.accion('verificar')
        evento = self.muestra.eventos.get()
        evento.observacion = 'alterado'
        with self.assertRaises(PermissionDenied):
            evento.save()
        with self.assertRaises(PermissionDenied):
            evento.delete()
        with self.assertRaises(PermissionDenied):
            EventoCustodia.objects.all().update(observacion='alterado')
        with self.assertRaises(PermissionDenied):
            EventoCustodia.objects.all().delete()

    def test_pantalla_de_custodia_enmascara_el_rut(self):
        respuesta = self.client.get(self.url, {'token': self.muestra.token_qr})
        self.assertNotContains(respuesta, '22.222.222-2')
        self.assertContains(respuesta, '222-2')


# --- CP-17: etiqueta QR ---------------------------------------------------------
class EtiquetaQRTests(DatosBase):

    def test_etiqueta_sin_nombre_ni_rut_completo_y_qr_generado_en_servidor(self):
        orden = self.crear_orden(cantidad=2)
        self.client.force_login(self.tecnologo)
        respuesta = self.client.get(reverse('etiqueta_qr', args=[orden.id]))
        contenido = respuesta.content.decode()
        self.assertEqual(contenido.count('<svg'), 2)
        self.assertNotIn('Paciente Sintética Dos', contenido)
        self.assertNotIn('22.222.222-2', contenido)
        self.assertNotIn('cdnjs', contenido)


# --- CP-18 a CP-22: emisión e integridad del informe -----------------------------------
@override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
class InformeTests(DatosBase):

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TEMPORAL, ignore_errors=True)

    def setUp(self):
        self.orden = self.entregar_laminas(self.crear_orden(cantidad=1))
        self.client.force_login(self.patologo)
        self.url = reverse('detalle_muestra', args=[self.orden.id])

    def finalizar(self, pin):
        return self.client.post(self.url, {
            'action': 'actualizar_diagnostico', 'estado': 'Finalizado',
            'nota': 'Diagnóstico sintético de prueba.', 'pin_firma': pin,
        })

    def test_pin_incorrecto_no_emite_informe(self):
        self.finalizar('0000')
        self.assertFalse(Informe.objects.exists())
        self.orden.refresh_from_db()
        self.assertNotEqual(self.orden.estado, 'Finalizado')

    def test_cp66_pin_incorrecto_conserva_el_texto_del_informe(self):
        respuesta = self.finalizar('0000')
        self.assertEqual(respuesta.status_code, 200)            # se vuelve a mostrar, sin redirigir
        self.assertContains(respuesta, 'Diagnóstico sintético de prueba.')
        self.assertContains(respuesta, 'El PIN no fue aceptado')
        # Nada se guarda hasta que la firma sea válida: al reintentar no queda la nota duplicada
        self.assertFalse(self.orden.comentarios.filter(tipo='Diagnóstico / Nota').exists())
        self.finalizar('4321')
        self.assertEqual(self.orden.comentarios.filter(tipo='Diagnóstico / Nota').count(), 1)
        self.assertTrue(Informe.objects.exists())

    def test_emision_guarda_pdf_y_hash_sha256_de_sus_bytes(self):
        self.finalizar('4321')
        informe = Informe.objects.get()
        with informe.archivo.open('rb') as archivo:
            contenido = archivo.read()
        self.assertTrue(contenido.startswith(b'%PDF'))
        self.assertEqual(informe.hash_sha256, hashlib.sha256(contenido).hexdigest())

    def test_descarga_entrega_el_mismo_archivo_registrado(self):
        self.finalizar('4321')
        informe = Informe.objects.get()
        respuesta = self.client.get(reverse('generar_pdf', args=[self.orden.id]))
        descargado = b''.join(respuesta.streaming_content)
        self.assertEqual(hashlib.sha256(descargado).hexdigest(), informe.hash_sha256)

    def test_verificacion_acepta_el_original_y_rechaza_un_pdf_alterado(self):
        self.finalizar('4321')
        informe = Informe.objects.get()
        with informe.archivo.open('rb') as archivo:
            original = archivo.read()
        url = reverse('verificar_informe')
        valido = self.client.post(url, {'archivo': SimpleUploadedFile('i.pdf', original, 'application/pdf')})
        self.assertTrue(valido.context['resultado']['valido'])
        alterado = self.client.post(url, {'archivo': SimpleUploadedFile('i.pdf', original + b' ', 'application/pdf')})
        self.assertFalse(alterado.context['resultado']['valido'])

    def test_informe_emitido_no_se_puede_modificar(self):
        self.finalizar('4321')
        informe = Informe.objects.get()
        informe.hash_sha256 = '0' * 64
        with self.assertRaises(PermissionDenied):
            informe.save()


# --- CP-23 a CP-28: control de acceso y auditoría --------------------------------------
class AccesoYAuditoriaTests(DatosBase):

    def test_laboratorio_no_entra_a_la_bandeja_del_patologo(self):
        self.client.force_login(self.tecnologo)
        respuesta = self.client.get(reverse('dashboard_patologo'))
        self.assertRedirects(respuesta, f"{settings.ACCESO_DENEGADO_URL}?next={reverse('dashboard_patologo')}",
                             target_status_code=403)

    def test_usuario_sin_rol_no_ve_fichas(self):
        self.client.force_login(self.sin_rol)
        respuesta = self.client.get(reverse('lista_pacientes'), follow=True)
        self.assertEqual(respuesta.status_code, 403)

    def test_anonimo_va_al_inicio_de_sesion(self):
        respuesta = self.client.get(reverse('lista_pacientes'))
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn('login', respuesta['Location'])

    def test_consultar_una_ficha_queda_registrado(self):
        orden = self.crear_orden()
        self.client.force_login(self.tecnologo)
        self.client.get(reverse('detalle_paciente', args=[orden.paciente.id]), REMOTE_ADDR='10.0.0.9')
        acceso = RegistroAcceso.objects.get()
        self.assertEqual(acceso.usuario, self.tecnologo)
        self.assertEqual(acceso.accion, 'VER_FICHA')
        self.assertEqual(acceso.objeto_id, str(orden.paciente.id))
        self.assertEqual(acceso.ip_origen, '10.0.0.9')

    def test_pin_de_firma_se_guarda_como_hash(self):
        form = PerfilPatologoForm({'first_name': 'Ana', 'last_name': 'Rojas', 'email': 'a@ejemplo.cl',
                                   'registro_medico': '123', 'pin_firma': '2468'}, instance=self.patologo)
        self.assertTrue(form.is_valid(), form.errors)
        usuario = form.save()
        self.assertNotEqual(usuario.pin_firma, '2468')
        self.assertTrue(usuario.verificar_pin('2468'))

    def test_sesion_expira_por_inactividad_a_los_10_minutos(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 600)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)


# --- CP-41 a CP-55: pruebas unitarias por clase de equivalencia y valores límite -------
from django.core.files.base import ContentFile  # noqa: E402
from django.test import RequestFactory, SimpleTestCase  # noqa: E402

from .models import generar_token_qr, obtener_ip  # noqa: E402
from .utils import qr_svg, sha256_de_bytes, verificar_integridad  # noqa: E402
from .views import rut_enmascarado  # noqa: E402


class ValidacionRutUnitariaTests(DatosBase):
    """Clases de equivalencia del RUT (Módulo 11) en OrdenClinicaForm.clean_rut."""

    def errores_rut(self, rut):
        datos = self.datos_formulario(rut=rut)
        datos['medico_solicitante'] = self.medico.id
        form = OrdenClinicaForm(datos)
        form.is_valid()
        return form.errors.get('rut')

    def test_cp41_rut_sin_puntos_ni_guion_es_valido(self):
        self.assertIsNone(self.errores_rut('111111111'))

    def test_cp42_digito_k_en_minuscula_es_valido(self):
        self.assertIsNone(self.errores_rut('10.000.013-k'))

    def test_cp43_cuerpo_con_letras_o_espacios_se_rechaza(self):
        for rut in ('11.1A1.111-1', '11 111 111-1'):
            self.assertIsNotNone(self.errores_rut(rut), rut)

    def test_cp44_rut_vacio_o_de_un_caracter_se_rechaza(self):
        for rut in ('', '1'):
            self.assertIsNotNone(self.errores_rut(rut), repr(rut))


class LimitesFormularioUnitariaTests(DatosBase):
    """Valores límite de cantidad y fechas del formulario de ingreso."""

    def formulario(self, **cambios):
        datos = self.datos_formulario(**cambios)
        datos['medico_solicitante'] = self.medico.id
        return OrdenClinicaForm(datos)

    def test_cp45_cantidad_uno_es_el_limite_inferior_aceptado(self):
        self.assertTrue(self.formulario(cantidad_muestras=1).is_valid())

    def test_cp46_fecha_inexistente_o_con_formato_ajeno_se_rechaza(self):
        for fecha in ('31/02/2026', '2026/10/20', '20-10-26'):
            form = self.formulario(fecha_toma=fecha)
            self.assertFalse(form.is_valid(), fecha)
            self.assertIn('fecha_toma', form.errors)

    def test_cp47_pin_de_firma_acepta_solo_4_a_6_digitos(self):
        base = {'first_name': 'Ana', 'last_name': 'Rojas', 'email': 'a@ejemplo.cl', 'registro_medico': '123'}
        for pin, esperado in (('123', False), ('1234', True), ('123456', True), ('1234567', False), ('12a4', False)):
            form = PerfilPatologoForm(dict(base, pin_firma=pin), instance=self.patologo)
            self.assertEqual(form.is_valid(), esperado, pin)


class ModelosUnitariaTests(DatosBase):
    """Métodos de los modelos que sostienen la trazabilidad."""

    def test_cp48_verificar_pin_rechaza_un_pin_distinto(self):
        self.assertTrue(self.patologo.verificar_pin('4321'))
        self.assertFalse(self.patologo.verificar_pin('1234'))
        self.assertFalse(self.sin_rol.verificar_pin('4321'))  # usuario sin PIN configurado

    def test_cp49_token_qr_tiene_32_hexadecimales_y_no_se_repite(self):
        tokens = {generar_token_qr() for _ in range(1000)}
        self.assertEqual(len(tokens), 1000)
        for token in list(tokens)[:50]:
            self.assertRegex(token, r'^[0-9A-F]{32}$')

    def test_cp50_crear_muestras_no_duplica_y_completa_las_faltantes(self):
        orden = self.crear_orden(cantidad=2)
        self.assertEqual(orden.crear_muestras(), [])  # segunda llamada no crea nada
        orden.cantidad_muestras = 3
        orden.save()
        nuevas = orden.crear_muestras()
        self.assertEqual([m.codigo for m in nuevas], [f"{orden.numero_correlativo}-03"])
        self.assertEqual(orden.muestras.count(), 3)


class UtilidadesUnitariaTests(SimpleTestCase):
    """Funciones auxiliares sin acceso a la base de datos."""

    def test_cp51_sha256_coincide_con_el_vector_de_prueba_fips_180_4(self):
        self.assertEqual(
            sha256_de_bytes(b'abc'),
            'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
        )

    def test_cp52_qr_se_entrega_como_svg_sin_declaracion_xml(self):
        svg = qr_svg('A1B2C3D4E5F60718293A4B5C6D7E8F90')
        self.assertTrue(svg.startswith('<svg'))
        self.assertNotIn('<?xml', svg)

    def test_cp53_rut_enmascarado_deja_solo_los_ultimos_digitos(self):
        self.assertEqual(rut_enmascarado('22.222.222-2'), '**.***.222-2')
        self.assertEqual(rut_enmascarado('10.000.013-k'), '**.***.013-K')
        self.assertEqual(rut_enmascarado('12'), '***')

    def test_cp54_ip_de_origen_considera_el_proxy_inverso(self):
        fabrica = RequestFactory()
        directa = fabrica.get('/', REMOTE_ADDR='10.0.0.7')
        con_proxy = fabrica.get('/', REMOTE_ADDR='127.0.0.1', HTTP_X_FORWARDED_FOR='10.0.0.8, 127.0.0.1')
        self.assertEqual(obtener_ip(directa), '10.0.0.7')
        self.assertEqual(obtener_ip(con_proxy), '10.0.0.8')
        self.assertIsNone(obtener_ip(None))


@override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
class IntegridadUnitariaTests(DatosBase):

    def test_cp55_verificar_integridad_detecta_un_archivo_alterado_en_disco(self):
        orden = self.crear_orden(cantidad=1)
        contenido = b'%PDF-1.7 informe sintetico'
        informe = Informe.objects.create(
            orden=orden, version=1, emitido_por=self.patologo,
            hash_sha256=hashlib.sha256(contenido).hexdigest(),
            archivo=ContentFile(contenido, name='prueba_v1.pdf'),
        )
        self.assertTrue(verificar_integridad(informe)[0])
        with open(informe.archivo.path, 'ab') as archivo:  # alteración fuera de la aplicación
            archivo.write(b' ')
        self.assertFalse(verificar_integridad(informe)[0])


# --- CP-56 a CP-65: bandeja de patología, asignación y chat interno -------------------
@override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
class BandejaYChatTests(DatosBase):

    def registrar_orden(self, **cambios):
        self.client.force_login(self.tecnologo)
        self.client.post(reverse('registrar_biopsia'), self.datos_formulario(**cambios))
        return OrdenClinica.objects.latest('id')

    def ids_en_sondeo(self, usuario):
        self.client.force_login(usuario)
        return [m['id'] for m in self.client.get(reverse('api_check_pendientes')).json()['muestras']]

    def test_cp56_la_orden_nueva_aparece_en_la_bandeja_y_en_el_sondeo_del_patologo(self):
        orden = self.registrar_orden()
        self.assertIn(orden.id, self.ids_en_sondeo(self.patologo))
        respuesta = self.client.get(reverse('dashboard_patologo'))
        self.assertContains(respuesta, orden.numero_correlativo)
        self.assertContains(respuesta, '**.***.111-1')          # RUT enmascarado en la tarjeta
        self.assertNotContains(respuesta, RUT_VALIDO)

    def test_cp57_sin_patologos_activos_la_orden_queda_libre_y_se_puede_tomar(self):
        self.patologo.is_active = False
        self.patologo.save()
        orden = self.registrar_orden()
        self.assertIsNone(orden.patologo)
        self.assertEqual(orden.estado, 'Ingresada')

        otro = crear_usuario('pat_2', 'Patólogo')
        self.assertIn(orden.id, self.ids_en_sondeo(otro))
        self.assertContains(self.client.get(reverse('dashboard_patologo')), 'Tomar Caso')
        self.client.post(reverse('asignar_patologo', args=[orden.id]))
        orden.refresh_from_db()
        self.assertEqual(orden.patologo, otro)
        self.assertEqual(orden.estado, 'En Evaluación')
        self.assertTrue(orden.comentarios.filter(tipo='Asignación Médica').exists())

    def test_cp58_un_patologo_no_puede_quitarle_el_caso_a_otro(self):
        orden = self.crear_orden()
        intruso = crear_usuario('pat_2', 'Patólogo')
        self.client.force_login(intruso)
        self.client.post(reverse('asignar_patologo', args=[orden.id]))
        orden.refresh_from_db()
        self.assertEqual(orden.patologo, self.patologo)
        self.assertNotIn(orden.id, self.ids_en_sondeo(intruso))

    def test_cp59_el_administrador_reasigna_y_queda_registrado(self):
        orden = self.crear_orden()
        nuevo = crear_usuario('pat_2', 'Patólogo', first_name='Luis', last_name='Mora')
        admin = User.objects.create_superuser('admin_t', password='Clave-Segura-2026')
        self.client.force_login(admin)
        self.assertContains(self.client.get(reverse('dashboard_patologo')), 'Reasignar a')
        self.client.post(reverse('asignar_patologo', args=[orden.id]), {'patologo_id': nuevo.id})
        orden.refresh_from_db()
        self.assertEqual(orden.patologo, nuevo)
        self.assertIn('Luis Mora', orden.comentarios.get(tipo='Asignación Médica').comentario)
        self.assertIn(orden.id, self.ids_en_sondeo(nuevo))

    def test_cp60_mensaje_del_laboratorio_enciende_la_alerta_del_patologo(self):
        orden = self.crear_orden()
        url = reverse('api_chat_examen', args=[orden.id])
        self.client.force_login(self.tecnologo)
        self.assertEqual(self.client.post(url, {'mensaje': 'Frasco 2 llegó sin rótulo'}).status_code, 201)
        orden.refresh_from_db()
        self.assertTrue(orden.alerta_chat_patologo)
        self.assertFalse(orden.alerta_chat_laboratorio)

        self.client.force_login(self.patologo)
        mensajes = self.client.get(url).json()['mensajes']
        self.assertEqual([m['texto'] for m in mensajes], ['Frasco 2 llegó sin rótulo'])
        self.assertFalse(mensajes[0]['es_mio'])
        self.client.post(url, {'action': 'marcar_leido'})
        orden.refresh_from_db()
        self.assertFalse(orden.alerta_chat_patologo)

    def test_cp61_respuesta_del_patologo_enciende_la_alerta_del_laboratorio_y_se_apaga_al_leer(self):
        orden = self.crear_orden()
        url = reverse('api_chat_examen', args=[orden.id])
        self.client.force_login(self.patologo)
        self.client.post(url, {'mensaje': 'Recibido, reviso el rótulo'})
        orden.refresh_from_db()
        self.assertTrue(orden.alerta_chat_laboratorio)

        self.client.force_login(self.tecnologo)
        self.client.post(url, {'action': 'marcar_leido'})
        orden.refresh_from_db()
        self.assertFalse(orden.alerta_chat_laboratorio)

    def test_cp62_mensajes_vacios_largos_o_en_orden_finalizada_se_rechazan(self):
        orden = self.crear_orden()
        url = reverse('api_chat_examen', args=[orden.id])
        self.client.force_login(self.tecnologo)
        self.assertEqual(self.client.post(url, {'mensaje': '   '}).status_code, 400)
        self.assertEqual(self.client.post(url, {'mensaje': 'x' * 1001}).status_code, 400)
        orden.estado = 'Finalizado'
        orden.save()
        self.assertEqual(self.client.post(url, {'mensaje': 'hola'}).status_code, 400)
        self.assertFalse(orden.comentarios.filter(tipo='Chat Interno').exists())

    def test_cp63_el_texto_del_chat_se_guarda_sin_interpretar(self):
        orden = self.crear_orden()
        url = reverse('api_chat_examen', args=[orden.id])
        self.client.force_login(self.tecnologo)
        self.client.post(url, {'mensaje': '<img src=x onerror=alert(1)>'})
        # La API entrega el texto literal; las plantillas lo insertan con textContent
        self.assertEqual(self.client.get(url).json()['mensajes'][0]['texto'], '<img src=x onerror=alert(1)>')

    def test_cp64_el_chat_exige_rol_autorizado(self):
        orden = self.crear_orden()
        self.client.force_login(self.sin_rol)
        respuesta = self.client.post(reverse('api_chat_examen', args=[orden.id]), {'mensaje': 'hola'})
        self.assertNotEqual(respuesta.status_code, 201)
        self.assertFalse(orden.comentarios.filter(tipo='Chat Interno').exists())

    def test_cp65_la_orden_finalizada_sale_de_la_bandeja(self):
        orden = self.crear_orden()
        self.assertIn(orden.id, self.ids_en_sondeo(self.patologo))
        orden.estado = 'Finalizado'
        orden.save()
        self.assertNotIn(orden.id, self.ids_en_sondeo(self.patologo))


# --- CP-67 a CP-71: coherencia de las fechas de la orden --------------------------------
class FechasOrdenTests(DatosBase):

    def formulario(self, toma, recepcion):
        datos = self.datos_formulario(fecha_toma=toma.strftime('%d/%m/%Y'), fecha_recepcion=recepcion.strftime('%d/%m/%Y'))
        datos['medico_solicitante'] = self.medico.id
        return OrdenClinicaForm(datos)

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        self.hoy = timezone.localdate()
        self.dia = timedelta(days=1)

    def test_cp67_toma_y_recepcion_el_mismo_dia_de_hoy_son_validas(self):
        self.assertTrue(self.formulario(self.hoy, self.hoy).is_valid())

    def test_cp68_toma_posterior_a_hoy_se_rechaza(self):
        form = self.formulario(self.hoy + self.dia, self.hoy + self.dia)
        self.assertFalse(form.is_valid())
        self.assertIn('fecha_toma', form.errors)

    def test_cp69_recepcion_anterior_a_la_toma_se_rechaza(self):
        form = self.formulario(self.hoy, self.hoy - self.dia)
        self.assertFalse(form.is_valid())
        self.assertIn('anterior a la fecha de toma', form.errors['fecha_recepcion'][0])

    def test_cp70_recepcion_posterior_a_hoy_se_rechaza(self):
        form = self.formulario(self.hoy - self.dia, self.hoy + self.dia)
        self.assertFalse(form.is_valid())
        self.assertIn('fecha_recepcion', form.errors)

    def test_cp71_la_vista_no_registra_la_orden_y_conserva_las_fechas(self):
        self.client.force_login(self.tecnologo)
        toma = self.hoy + self.dia
        # El selector de fecha del navegador envía AAAA-MM-DD
        respuesta = self.client.post(reverse('registrar_biopsia'), self.datos_formulario(
            fecha_toma=toma.isoformat(), fecha_recepcion=self.hoy.isoformat()))
        self.assertEqual(respuesta.status_code, 200)
        self.assertFalse(OrdenClinica.objects.exists())
        self.assertContains(respuesta, 'no puede ser posterior a hoy')
        self.assertContains(respuesta, f'value="{toma.isoformat()}"')   # el campo no queda en blanco


# --- CP-72 a CP-75: estado coherente con la asignación ---------------------------------
class EstadoSinPatologoTests(DatosBase):

    def test_cp72_orden_sin_patologo_no_queda_en_evaluacion(self):
        orden = self.crear_orden()
        orden.patologo = None
        orden.save()
        self.assertEqual(orden.estado, 'Ingresada')

    def test_cp73_al_eliminar_al_patologo_sus_casos_abiertos_vuelven_a_la_bandeja(self):
        otro = crear_usuario('pat_temp', 'Patólogo')
        abierta = self.crear_orden(correlativo='BIO-ABIERTA', patologo=otro)
        cerrada = OrdenClinica.objects.create(
            numero_correlativo='BIO-CERRADA', paciente=abierta.paciente, medico_solicitante=self.medico,
            tipo_examen=self.tipo, laboratorio=self.lab, fecha_toma=date(2026, 10, 20),
            fecha_recepcion=date(2026, 10, 21), cantidad_muestras=1, numero_fragmentos=1,
            estado='Finalizado', patologo=otro,
        )
        otro.delete()
        abierta.refresh_from_db()
        self.assertIsNone(abierta.patologo)
        self.assertEqual(abierta.estado, 'Ingresada')
        cerrada.refresh_from_db()
        self.assertEqual(cerrada.estado, 'Finalizado')     # lo cerrado no se toca

    def test_cp74_al_deshabilitar_al_patologo_sus_casos_vuelven_a_la_bandeja(self):
        orden = self.crear_orden()
        self.patologo.is_active = False
        self.patologo.save()
        orden.refresh_from_db()
        self.assertIsNone(orden.patologo)
        self.assertEqual(orden.estado, 'Ingresada')
        otro = crear_usuario('pat_2', 'Patólogo')
        self.client.force_login(otro)
        ids = [m['id'] for m in self.client.get(reverse('api_check_pendientes')).json()['muestras']]
        self.assertIn(orden.id, ids)

    @override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
    def test_cp75_quien_evalua_un_caso_libre_queda_como_responsable(self):
        orden = self.entregar_laminas(self.crear_orden())
        orden.patologo = None
        orden.save()
        self.client.force_login(self.patologo)
        self.client.post(reverse('detalle_muestra', args=[orden.id]), {
            'action': 'actualizar_diagnostico', 'estado': 'En Evaluación', 'nota': 'Descripción macroscópica.'})
        orden.refresh_from_db()
        self.assertEqual(orden.patologo, self.patologo)
        self.assertEqual(orden.estado, 'En Evaluación')


# --- CP-76 a CP-79: acceso al segundo factor y restablecimiento por el administrador ---
class SegundoFactorTests(DatosBase):

    def vincular_2fa(self, usuario):
        from django_otp.plugins.otp_totp.models import TOTPDevice
        return TOTPDevice.objects.create(user=usuario, name='default', confirmed=True)

    def test_cp76_todos_los_roles_ven_el_estado_del_2fa_en_la_barra(self):
        self.client.force_login(self.tecnologo)
        respuesta = self.client.get(reverse('dashboard'))
        self.assertContains(respuesta, '2FA pendiente')
        self.assertContains(respuesta, reverse('two_factor:profile'))
        self.vincular_2fa(self.tecnologo)
        self.assertContains(self.client.get(reverse('dashboard')), '2FA activo')

    def test_cp77_la_pagina_de_seguridad_ofrece_los_codigos_de_respaldo(self):
        from django_otp import DEVICE_ID_SESSION_KEY
        dispositivo = self.vincular_2fa(self.patologo)
        self.client.force_login(self.patologo)
        sesion = self.client.session                    # sesión verificada con el segundo factor
        sesion[DEVICE_ID_SESSION_KEY] = dispositivo.persistent_id
        sesion.save()
        self.assertContains(self.client.get(reverse('two_factor:profile')), 'Códigos de respaldo')
        respuesta = self.client.get(reverse('two_factor:backup_tokens'))
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotContains(respuesta, 'Provide a template')    # usa la plantilla de Biogest

    def test_cp78_el_administrador_restablece_el_2fa_y_queda_registrado(self):
        from django_otp import devices_for_user
        self.vincular_2fa(self.tecnologo)
        admin = User.objects.create_superuser('admin_t', password='Clave-Segura-2026')
        self.client.force_login(admin)
        self.assertContains(self.client.get(reverse('admin_gestion_rapida')), 'restablecer_2fa')
        self.client.post(reverse('admin_gestion_rapida'), {'action': 'restablecer_2fa', 'user_id': self.tecnologo.id})
        self.assertEqual(list(devices_for_user(self.tecnologo, confirmed=None)), [])
        registro = RegistroAcceso.objects.get(accion='RESTABLECER_2FA')
        self.assertEqual((registro.usuario, registro.objeto_id), (admin, str(self.tecnologo.id)))

    def test_cp79_solo_el_administrador_puede_restablecer_el_2fa(self):
        from django_otp import devices_for_user
        self.vincular_2fa(self.tecnologo)
        self.client.force_login(self.patologo)
        self.client.post(reverse('admin_gestion_rapida'), {'action': 'restablecer_2fa', 'user_id': self.tecnologo.id})
        self.assertEqual(len(list(devices_for_user(self.tecnologo))), 1)


# --- CP-80 a CP-84: el diagnóstico depende del recorrido físico de la muestra -----------
@override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
class LaminasYDiagnosticoTests(DatosBase):

    def bandeja(self):
        self.client.force_login(self.patologo)
        return self.client.get(reverse('dashboard_patologo'))

    def test_cp80_orden_recien_ingresada_aparece_en_laboratorio_y_no_para_diagnostico(self):
        orden = self.crear_orden(cantidad=2)
        respuesta = self.bandeja()
        self.assertIn(orden, respuesta.context['en_laboratorio'])
        self.assertNotIn(orden, respuesta.context['listas_diagnostico'])
        self.assertEqual(orden.patologo, self.patologo)          # sigue asignada desde el ingreso (plazo GES)

    def test_cp81_con_todas_las_laminas_entregadas_pasa_a_listas_para_diagnostico(self):
        orden = self.crear_orden(cantidad=2)
        primera, segunda = orden.muestras.all()
        primera.estado = Muestra.Estado.DIAGNOSTICO
        primera.save()
        self.assertFalse(OrdenClinica.objects.get(pk=orden.pk).lista_para_diagnostico)   # falta un frasco
        segunda.estado = Muestra.Estado.DIAGNOSTICO
        segunda.save()
        self.assertIn(orden, self.bandeja().context['listas_diagnostico'])
        estado = {m['id']: m['lista'] for m in self.client.get(reverse('api_check_pendientes')).json()['muestras']}
        self.assertTrue(estado[orden.id])

    def test_cp82_no_se_registra_diagnostico_ni_se_emite_sin_laminas(self):
        orden = self.crear_orden(cantidad=1)
        self.client.force_login(self.patologo)
        respuesta = self.client.post(reverse('detalle_muestra', args=[orden.id]), {
            'action': 'actualizar_diagnostico', 'estado': 'Finalizado',
            'nota': 'Diagnóstico anticipado.', 'pin_firma': '4321'})
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'faltan las láminas')
        self.assertContains(respuesta, 'Diagnóstico anticipado.')       # el texto no se pierde
        orden.refresh_from_db()
        self.assertNotEqual(orden.estado, 'Finalizado')
        self.assertFalse(Informe.objects.exists())
        self.assertFalse(orden.comentarios.filter(tipo='Diagnóstico / Nota').exists())

    def test_cp83_la_entrega_de_laminas_por_custodia_habilita_el_diagnostico(self):
        orden = self.crear_orden(cantidad=1)
        muestra = orden.muestras.get()
        self.client.force_login(self.tecnologo)
        url = reverse('custodia_escanear')
        for accion in ('verificar', 'macroscopia', 'procesamiento', 'patologo'):
            self.client.post(url, {'token': muestra.token_qr, 'accion': accion})
        self.assertTrue(OrdenClinica.objects.get(pk=orden.pk).lista_para_diagnostico)
        self.client.force_login(self.patologo)
        self.client.post(reverse('detalle_muestra', args=[orden.id]), {
            'action': 'actualizar_diagnostico', 'estado': 'Finalizado',
            'nota': 'Diagnóstico con láminas.', 'pin_firma': '4321'})
        self.assertTrue(Informe.objects.filter(orden=orden).exists())

    @override_settings(BIOGEST_DIAGNOSTICO_DESDE='MACROSCOPIA')
    def test_cp84_la_etapa_de_inicio_del_diagnostico_es_configurable(self):
        orden = self.crear_orden(cantidad=1)
        orden.muestras.update(estado=Muestra.Estado.MACROSCOPIA)
        self.assertTrue(OrdenClinica.objects.get(pk=orden.pk).lista_para_diagnostico)
        orden.muestras.update(estado=Muestra.Estado.RETENIDA)
        self.assertFalse(OrdenClinica.objects.get(pk=orden.pk).lista_para_diagnostico)
