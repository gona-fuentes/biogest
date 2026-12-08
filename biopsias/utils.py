"""
Servicios de Biogest que no dependen de una vista en particular:
generación del PDF en el servidor, emisión y verificación de informes,
códigos QR y envío por correo.
"""
import hashlib
import io
from pathlib import Path

import qrcode
import qrcode.image.svg
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.db import transaction
from django.template.loader import render_to_string

from .models import Informe, obtener_ip


def cargar_weasyprint():
    """
    Importa WeasyPrint recién cuando se va a generar un PDF.

    WeasyPrint se apoya en las bibliotecas GTK del sistema operativo. Si faltan,
    importarla al inicio del módulo tumbaba el proyecto completo y ninguna
    pantalla cargaba. Haciéndolo aquí, el sitio funciona igual y solo falla la
    emisión del PDF, con un mensaje que explica qué instalar.
    """
    try:
        from weasyprint import HTML
    except OSError as error:  # faltan las DLL de GTK (caso habitual en Windows)
        raise RuntimeError(
            "WeasyPrint no encuentra las bibliotecas GTK del sistema, necesarias "
            "para generar los PDF. En Windows instale 'GTK3 Runtime Environment' "
            "y vuelva a abrir la consola."
        ) from error
    return HTML


def sha256_de_bytes(contenido):
    return hashlib.sha256(contenido).hexdigest()


def qr_svg(texto):
    """QR generado en el servidor como SVG en línea: sin bibliotecas externas en el navegador (RD-09)."""
    imagen = qrcode.make(
        texto,
        image_factory=qrcode.image.svg.SvgPathImage,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=10,
        # Zona de silencio de 2 módulos; el margen de la etiqueta completa el resto que piden los lectores
        border=2,
    )
    salida = io.BytesIO()
    imagen.save(salida)
    svg = salida.getvalue().decode('utf-8')
    # Se quita la declaración XML para poder incrustarlo en el HTML
    return svg[svg.find('<svg'):]


def generar_pdf_informe(orden, informe=None, request=None):
    """Renderiza el informe con WeasyPrint en el servidor (RD-02). Devuelve los bytes del PDF."""
    diagnosticos = orden.comentarios.filter(tipo='Diagnóstico / Nota').order_by('created_at')
    contexto = {
        'muestra': orden,
        'diagnosticos': diagnosticos,
        'informe': informe,
        'modo_pdf': True,
        # Ruta local como URI (funciona igual en Windows y Linux) para que WeasyPrint no pida la imagen por HTTP
        'firma_uri': Path(orden.patologo.firma.path).as_uri() if orden.patologo and orden.patologo.firma else None,
    }
    html_string = render_to_string('biopsias/informe_pdf.html', contexto)
    base_url = request.build_absolute_uri('/') if request else str(settings.BASE_DIR)
    HTML = cargar_weasyprint()
    return HTML(string=html_string, base_url=base_url).write_pdf()


@transaction.atomic
def emitir_informe(orden, usuario, request=None):
    """
    Genera el PDF definitivo, calcula su SHA-256 sobre los bytes exactos y lo
    guarda como una nueva versión. Las versiones anteriores no se tocan.
    """
    ultima = orden.informes.order_by('-version').first()
    version = (ultima.version + 1) if ultima else 1
    informe = Informe(orden=orden, version=version, emitido_por=usuario, ip_origen=obtener_ip(request))
    pdf_bytes = generar_pdf_informe(orden, informe=informe, request=request)
    informe.hash_sha256 = sha256_de_bytes(pdf_bytes)
    informe.archivo = ContentFile(pdf_bytes, name=f"{orden.numero_correlativo}_v{version}.pdf")
    informe.save()
    return informe


def verificar_integridad(informe):
    """Recalcula la huella del archivo guardado y la compara con la registrada al emitir (IG-05)."""
    with informe.archivo.open('rb') as archivo:
        actual = sha256_de_bytes(archivo.read())
    return actual == informe.hash_sha256, actual


def enviar_informe_por_correo(orden, email_destino, request=None):
    """Envía al médico solicitante el PDF emitido, el mismo archivo cuya huella está registrada."""
    informe = orden.informe_vigente
    if informe is None:
        raise ValueError("La orden no tiene un informe emitido.")

    asunto = f"Informe Histopatológico Finalizado - {orden.numero_correlativo}"
    cuerpo_html = f"""
    <div style="font-family: Arial, sans-serif; color: #333; max-width: 600px; padding: 20px; border: 1px solid #e5e7eb; border-radius: 8px;">
        <h2 style="color: #047857; border-bottom: 2px solid #047857; padding-bottom: 10px;">Informe Histopatológico Finalizado</h2>
        <p>Estimado(a) Colega,</p>
        <p>Se emitió el informe correspondiente a la orden <strong>{orden.numero_correlativo}</strong>
        de <strong>{orden.paciente.nombre_preferente}</strong>.</p>
        <p>Adjunto encontrará el documento oficial en PDF. Código de verificación: <strong>{informe.codigo_verificacion}</strong>.</p>
        <br>
        <p style="font-size: 12px; color: #6b7280; border-top: 1px solid #e5e7eb; padding-top: 10px;">
            Atentamente,<br><strong>Equipo Biogest</strong>
        </p>
    </div>
    """
    email = EmailMessage(subject=asunto, body=cuerpo_html, to=[email_destino])
    email.content_subtype = "html"
    with informe.archivo.open('rb') as archivo:
        email.attach(f"Informe_{orden.numero_correlativo}_v{informe.version}.pdf", archivo.read(), 'application/pdf')
    email.send(fail_silently=False)
