"""
Carga datos sintéticos para la demostración de Biogest.

Uso:
    python manage.py cargar_demo

Crea pacientes con RUT válido por Módulo 11 (inventados), médicos, tipos de examen y
órdenes en todas las etapas del recorrido: finalizadas con informe emitido, con láminas
entregadas, en laboratorio, retenida por discrepancia, recién ingresada y sin patólogo.
No borra nada: si una orden de demostración ya existe (correlativos BIO-DE....), la omite.
Todos los datos son ficticios (Ley N.° 19.628 y Ley N.° 21.719).
"""
from datetime import datetime, time, timedelta
from itertools import cycle

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from biopsias.models import (
    Comentario, EventoCustodia, Informe, Medico, Muestra, OrdenClinica, Paciente, TipoExamen,
)
from biopsias.utils import generar_pdf_informe, sha256_de_bytes
from usuarios.models import Laboratorio

User = get_user_model()
E = Muestra.Estado

# Recorrido de un frasco: (acción de custodia, tipo de evento, estado al que llega)
RECORRIDO = [
    (EventoCustodia.Tipo.VERIFICACION, E.VERIFICADA, 'Frasco verificado contra la orden en recepción.'),
    (EventoCustodia.Tipo.TRASPASO, E.MACROSCOPIA, 'Entregado a macroscopía.'),
    (EventoCustodia.Tipo.TRASPASO, E.PROCESAMIENTO, 'Pasa a procesamiento histológico.'),
    (EventoCustodia.Tipo.TRASPASO, E.DIAGNOSTICO, 'Láminas entregadas al patólogo.'),
    (EventoCustodia.Tipo.TRASPASO, E.ARCHIVADA, 'Bloques y láminas archivados.'),
]
ORDEN_ESTADOS = [E.INGRESADA, E.VERIFICADA, E.MACROSCOPIA, E.PROCESAMIENTO, E.DIAGNOSTICO, E.ARCHIVADA]


def rut_valido(cuerpo):
    """Devuelve el RUT con puntos y guion y su dígito verificador por Módulo 11."""
    suma = sum(int(d) * f for d, f in zip(reversed(str(cuerpo)), cycle(range(2, 8))))
    resto = 11 - (suma % 11)
    dv = '0' if resto == 11 else 'K' if resto == 10 else str(resto)
    return f"{cuerpo:,}".replace(',', '.') + f"-{dv}"


# Pacientes ficticias: (cuerpo del RUT, nombre registral, nombre social, sexo, fecha de nacimiento)
PACIENTES = [
    (12483917, 'María José Fuentealba Rojas', '', 'F', '1979-03-14'),
    (15702348, 'Carolina Andrea Muñoz Tapia', '', 'F', '1984-07-02'),
    (9845123, 'Rosa Elena Vega Lagos', '', 'F', '1961-11-23'),
    (17394852, 'Daniel Ignacio Rojas Vera', 'Daniela Rojas Vera', 'O', '1992-05-30'),
    (13562781, 'Patricia Alejandra Soto Bravo', '', 'F', '1975-01-19'),
    (16208374, 'Valentina Paz Contreras Díaz', '', 'F', '1988-09-08'),
    (10938476, 'Juana Isabel Morales Pino', '', 'F', '1966-04-11'),
    (18450297, 'Francisca Belén Araya Núñez', '', 'F', '1995-12-03'),
    (14127659, 'Gloria Marcela Herrera Silva', '', 'F', '1971-06-27'),
    (11274530, 'Ana María Castillo Reyes', '', 'F', '1968-02-16'),
    (19083746, 'Javiera Antonia Saavedra Molina', '', 'F', '1997-08-21'),
    (8732915, 'Luisa del Carmen Paredes Ortiz', '', 'F', '1958-10-05'),
]

DIAGNOSTICOS = [
    'Endometrio proliferativo, sin atipias. No se observa hiperplasia ni neoplasia.',
    'Cervicitis crónica inespecífica. Metaplasia escamosa madura. Negativo para lesión intraepitelial.',
    'Lesión intraepitelial escamosa de alto grado (NIE II-III). Se sugiere conización.',
    'Pólipo endometrial benigno. Sin atipias.',
    'Endometrio secretor, compatible con fase lútea. Sin alteraciones.',
    'Cervicitis crónica con cambios reactivos. Negativo para malignidad.',
    'Lesión intraepitelial escamosa de bajo grado (NIE I) asociada a efecto citopático por VPH.',
    'Hiperplasia endometrial sin atipias.',
]


class Command(BaseCommand):
    help = 'Carga pacientes y órdenes sintéticas en todas las etapas del recorrido, para la demostración.'

    def add_arguments(self, parser):
        parser.add_argument('--patologo', help='Usuario del patólogo al que se asignan los casos (por defecto, el primer patólogo activo).')
        parser.add_argument('--laboratorio', help='Usuario de laboratorio que registra los eventos (por defecto, el primero activo).')

    def handle(self, *args, **opciones):
        self.patologo = self.usuario_del_grupo('Patólogo', opciones.get('patologo'))
        self.tecnologo = self.usuario_del_grupo('Laboratorio', opciones.get('laboratorio'))
        if not self.patologo.pin_firma:
            raise CommandError(f"El patólogo {self.patologo.username} no tiene PIN de firma; configúrelo en 'Mi Firma Digital'.")
        self.hoy = timezone.localdate()

        with transaction.atomic():
            self.catalogos()
            self.pacientes = [self.paciente(*datos) for datos in PACIENTES]
            creadas = self.ordenes()

        self.stdout.write(self.style.SUCCESS(f"Listo: {creadas} órdenes de demostración nuevas."))
        self.stdout.write(f"Patólogo asignado: {self.patologo.username} · Eventos de custodia a nombre de: {self.tecnologo.username}")
        self.stdout.write("Los informes de demostración se envían a biogest@acrenativo.cl (correo de los médicos de prueba).")

    # --- catálogos ---------------------------------------------------------------------
    def usuario_del_grupo(self, grupo, username):
        usuarios = User.objects.filter(groups__name=grupo, is_active=True).order_by('id')
        if username:
            usuarios = usuarios.filter(username=username)
        usuario = usuarios.first()
        if usuario is None:
            raise CommandError(f"No hay un usuario activo del grupo '{grupo}'. Créelo en el Panel de Administración.")
        return usuario

    def catalogos(self):
        Group.objects.get_or_create(name='Laboratorio')
        Group.objects.get_or_create(name='Patólogo')
        self.lab, _ = Laboratorio.objects.get_or_create(
            rut=rut_valido(61606400), defaults={'nombre': 'Policlínico de la Mujer (demo)'})
        self.tipos = {}
        for nombre in ('Biopsia de Endometrio', 'Biopsia de Cuello Uterino'):
            self.tipos[nombre], _ = TipoExamen.objects.get_or_create(nombre=nombre, defaults={'activo': True})
        self.medicos = []
        for nombre in ('Dra. Fernanda Ibáñez (demo)', 'Dr. Rodrigo Salinas (demo)'):
            medico, _ = Medico.objects.get_or_create(nombre=nombre, defaults={'email': 'biogest@acrenativo.cl'})
            self.medicos.append(medico)

    def paciente(self, cuerpo, nombre, social, sexo, nacimiento):
        rut = rut_valido(cuerpo)
        paciente, _ = Paciente.objects.get_or_create(rut=rut, defaults={
            'nombre_completo': nombre,
            'nombre_social': social or None,
            'sexo': sexo,
            'fecha_nacimiento': nacimiento,
            'telefono': f"+5699{cuerpo % 10000000:07d}",
            'email': f"paciente{cuerpo % 1000}@example.com",
        })
        return paciente

    # --- órdenes -----------------------------------------------------------------------
    def ordenes(self):
        endometrio = self.tipos['Biopsia de Endometrio']
        cervical = self.tipos['Biopsia de Cuello Uterino']
        p = self.pacientes
        planes = [
            # Historial finalizado, para el TAT y los gráficos: (correlativo, paciente, tipo, días atrás, frascos, días hasta el informe)
            ('BIO-DE0001', p[0], endometrio, 88, 1, 14, {'diagnostico': 0}),
            ('BIO-DE0002', p[1], cervical, 80, 2, 17, {'diagnostico': 1}),
            ('BIO-DE0003', p[4], endometrio, 66, 1, 12, {'diagnostico': 3}),
            ('BIO-DE0004', p[5], cervical, 58, 1, 15, {'diagnostico': 5, 'discrepancia_resuelta': True}),
            ('BIO-DE0005', p[6], endometrio, 44, 2, 11, {'diagnostico': 4}),
            ('BIO-DE0006', p[8], cervical, 37, 1, 13, {'diagnostico': 6}),
            ('BIO-DE0007', p[9], endometrio, 29, 1, 10, {'diagnostico': 7}),
            ('BIO-DE0008', p[11], cervical, 21, 1, 12, {'diagnostico': 2, 'critico': True}),
        ]
        creadas = 0
        for correlativo, paciente, tipo, dias, frascos, tat, extra in planes:
            if not OrdenClinica.objects.filter(numero_correlativo=correlativo).exists():
                self.orden_finalizada(correlativo, paciente, tipo, dias, frascos, tat, **extra)
                creadas += 1

        abiertas = [
            # (correlativo, paciente, tipo, días atrás, etapas de cada frasco, opciones)
            ('BIO-DE0101', p[2], endometrio, 9, [E.DIAGNOSTICO, E.DIAGNOSTICO], {'chat': True}),
            ('BIO-DE0102', p[7], cervical, 6, [E.DIAGNOSTICO], {'critico': True}),
            ('BIO-DE0103', p[3], cervical, 4, [E.DIAGNOSTICO, E.PROCESAMIENTO, E.MACROSCOPIA], {}),
            ('BIO-DE0104', p[10], endometrio, 3, [E.VERIFICADA], {}),
            ('BIO-DE0105', p[0], cervical, 2, [E.RETENIDA], {}),
            ('BIO-DE0106', p[4], endometrio, 0, [E.INGRESADA, E.INGRESADA], {}),
            ('BIO-DE0107', p[6], cervical, 1, [E.INGRESADA], {'sin_patologo': True}),
            ('BIO-DE0108', p[9], endometrio, 19, [E.PROCESAMIENTO], {}),
        ]
        for correlativo, paciente, tipo, dias, etapas, extra in abiertas:
            if not OrdenClinica.objects.filter(numero_correlativo=correlativo).exists():
                self.orden_abierta(correlativo, paciente, tipo, dias, etapas, **extra)
                creadas += 1
        return creadas

    def momento(self, fecha, hora=9, minutos=0):
        return timezone.make_aware(datetime.combine(fecha, time(hora, minutos)))

    def crear_orden(self, correlativo, paciente, tipo, recepcion, frascos, estado, patologo):
        orden = OrdenClinica.objects.create(
            numero_correlativo=correlativo, paciente=paciente, tipo_examen=tipo, laboratorio=self.lab,
            medico_solicitante=self.medicos[int(correlativo[-1]) % 2],
            fecha_toma=recepcion - timedelta(days=1), fecha_recepcion=recepcion,
            cantidad_muestras=frascos, numero_fragmentos=frascos + 1, estado=estado, patologo=patologo,
        )
        orden.crear_muestras()
        responsable = f"Asignada automáticamente a Dr(a). {patologo.last_name or patologo.username} (balance de carga)." if patologo else "Pendiente de asignación médica."
        Comentario.objects.create(
            examen=orden, user=self.tecnologo, tipo='Creación / Ingreso',
            comentario=f"Se ingresó la orden {correlativo} con {frascos} muestra(s). {responsable}",
        )
        return orden

    def avanzar(self, muestra, hasta, inicio, discrepancia_resuelta=False, archivo_en=None):
        """Registra el recorrido del frasco con eventos de custodia fechados, hasta la etapa indicada."""
        instante = inicio
        EventoCustodia.objects.create(
            muestra=muestra, tipo=EventoCustodia.Tipo.RECEPCION, estado_anterior='', estado_nuevo=E.INGRESADA,
            usuario=self.tecnologo, fecha_hora=instante, observacion='Ingreso de la orden en recepción.')
        estado = E.INGRESADA
        if discrepancia_resuelta:
            instante += timedelta(minutes=12)
            EventoCustodia.objects.create(
                muestra=muestra, tipo=EventoCustodia.Tipo.DISCREPANCIA, estado_anterior=estado, estado_nuevo=E.RETENIDA,
                usuario=self.tecnologo, fecha_hora=instante,
                observacion='El rótulo manual del frasco no coincide con la orden en papel.')
            instante += timedelta(hours=2)
            EventoCustodia.objects.create(
                muestra=muestra, tipo=EventoCustodia.Tipo.RESOLUCION, estado_anterior=E.RETENIDA, estado_nuevo=estado,
                usuario=self.tecnologo, fecha_hora=instante,
                observacion='Se confirmó la identidad con la matrona que envió la muestra; se corrigió el rótulo.')
        if hasta == E.RETENIDA:
            instante += timedelta(minutes=15)
            EventoCustodia.objects.create(
                muestra=muestra, tipo=EventoCustodia.Tipo.DISCREPANCIA, estado_anterior=estado, estado_nuevo=E.RETENIDA,
                usuario=self.tecnologo, fecha_hora=instante,
                observacion='El frasco escaneado indica otra orden que la recibida en papel. Muestra retenida.')
            estado = E.RETENIDA
        else:
            for tipo, destino, observacion in RECORRIDO:
                if ORDEN_ESTADOS.index(destino) > ORDEN_ESTADOS.index(hasta):
                    break
                instante += timedelta(hours=20) if destino != E.VERIFICADA else timedelta(minutes=20)
                if destino == E.ARCHIVADA and archivo_en:
                    instante = max(instante, archivo_en)  # se archiva después de emitido el informe
                EventoCustodia.objects.create(
                    muestra=muestra, tipo=tipo, estado_anterior=estado, estado_nuevo=destino,
                    usuario=self.tecnologo, fecha_hora=instante, observacion=observacion)
                estado = destino
        muestra.estado = estado
        muestra.save()

    def orden_finalizada(self, correlativo, paciente, tipo, dias, frascos, tat, diagnostico, critico=False, discrepancia_resuelta=False):
        recepcion = self.hoy - timedelta(days=dias)
        orden = self.crear_orden(correlativo, paciente, tipo, recepcion, frascos, 'En Evaluación', self.patologo)
        entrega = recepcion + timedelta(days=tat)
        for n, muestra in enumerate(orden.muestras.all()):
            self.avanzar(muestra, E.ARCHIVADA, self.momento(recepcion, 9, 5 * n),
                         discrepancia_resuelta=discrepancia_resuelta and n == 0,
                         archivo_en=self.momento(entrega + timedelta(days=1), 10, 5 * n))
        Comentario.objects.create(examen=orden, user=self.patologo, tipo='Diagnóstico / Nota',
                                  comentario=DIAGNOSTICOS[diagnostico])
        if critico:
            Comentario.objects.create(examen=orden, user=self.patologo, tipo='Alerta Médica',
                                      comentario='ALERTA: Se marcó la muestra como RESULTADO CRÍTICO / URGENTE.')
        orden.resultado_critico = critico
        orden.estado = 'Finalizado'
        orden.informe_cerrado = True
        orden.fecha_entrega = entrega
        orden.save()
        informe = self.emitir(orden, self.momento(orden.fecha_entrega, 16))
        Comentario.objects.create(examen=orden, user=self.patologo, tipo='Emisión de informe',
                                  comentario=f"Informe emitido versión {informe.version}. SHA-256: {informe.hash_sha256}")

    def emitir(self, orden, fecha):
        """Igual que la emisión real (PDF en el servidor y SHA-256 de sus bytes), con la fecha del caso."""
        informe = Informe(orden=orden, version=1, emitido_por=self.patologo, fecha_emision=fecha)
        pdf = generar_pdf_informe(orden, informe=informe)
        informe.hash_sha256 = sha256_de_bytes(pdf)
        informe.archivo = ContentFile(pdf, name=f"{orden.numero_correlativo}_v1.pdf")
        informe.save()
        return informe

    def orden_abierta(self, correlativo, paciente, tipo, dias, etapas, chat=False, critico=False, sin_patologo=False):
        recepcion = self.hoy - timedelta(days=dias)
        patologo = None if sin_patologo else self.patologo
        orden = self.crear_orden(correlativo, paciente, tipo, recepcion, len(etapas),
                                 'Ingresada' if sin_patologo else 'En Evaluación', patologo)
        for n, (muestra, etapa) in enumerate(zip(orden.muestras.all(), etapas)):
            inicio = self.momento(recepcion, 9, 5 * n)
            self.avanzar(muestra, etapa, inicio)
        if critico:
            orden.resultado_critico = True
            orden.save()
            Comentario.objects.create(examen=orden, user=self.patologo, tipo='Alerta Médica',
                                      comentario='ALERTA: Se marcó la muestra como RESULTADO CRÍTICO / URGENTE.')
        if chat:
            Comentario.objects.create(examen=orden, user=self.tecnologo, tipo='Chat Interno',
                                      comentario='Doctor, el frasco 2 llegó con poco formalina. Se procesó igual, queda registrado.')
            orden.alerta_chat_patologo = True
            orden.save()
