from django.core.management.base import BaseCommand

from biopsias.models import Informe
from biopsias.utils import verificar_integridad


class Command(BaseCommand):
    help = (
        "Recalcula la huella SHA-256 de todos los informes guardados y la compara con la "
        "registrada al emitirlos. Entrega el valor del indicador IG-05 (integridad verificable)."
    )

    def handle(self, *args, **options):
        total = conformes = 0
        for informe in Informe.objects.select_related('orden').order_by('fecha_emision'):
            total += 1
            try:
                integro, _ = verificar_integridad(informe)
            except FileNotFoundError:
                integro = False
            if integro:
                conformes += 1
            else:
                self.stdout.write(self.style.ERROR(
                    f"NO CONFORME: {informe.orden.numero_correlativo} v{informe.version} "
                    "(incidente de seguridad, reportar según Ley 21.663)"
                ))
        porcentaje = (conformes / total * 100) if total else 100.0
        self.stdout.write(f"Informes verificados: {total}")
        self.stdout.write(f"Conformes: {conformes}")
        self.stdout.write(self.style.SUCCESS(f"IG-05 Integridad verificable: {porcentaje:.1f} %"))
