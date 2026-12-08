from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import (
    Comentario, EventoCustodia, Informe, Medico, Muestra, OrdenClinica,
    Paciente, PlantillaPatologo, RegistroAcceso, TipoExamen,
)


@admin.register(Paciente)
class PacienteAdmin(SimpleHistoryAdmin):
    list_display = ('rut', 'nombre_completo', 'nombre_social', 'sexo', 'fecha_nacimiento', 'created_at')
    search_fields = ('rut', 'nombre_completo', 'nombre_social', 'email')


@admin.register(Medico)
class MedicoAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'created_at')
    search_fields = ('nombre',)


@admin.register(TipoExamen)
class TipoExamenAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'activo')
    list_filter = ('activo',)
    search_fields = ('nombre',)


class MuestraInline(admin.TabularInline):
    model = Muestra
    extra = 0
    fields = ('numero', 'codigo', 'descripcion', 'estado')
    readonly_fields = ('codigo', 'estado')
    can_delete = False


@admin.register(OrdenClinica)
class OrdenClinicaAdmin(SimpleHistoryAdmin):
    list_display = ('numero_correlativo', 'paciente', 'tipo_examen', 'cantidad_muestras', 'estado', 'patologo', 'resultado_critico', 'informe_cerrado', 'fecha_recepcion')
    list_filter = ('estado', 'resultado_critico', 'informe_cerrado', 'tipo_examen')
    search_fields = ('numero_correlativo', 'paciente__rut', 'paciente__nombre_completo')
    raw_id_fields = ('paciente',)
    inlines = [MuestraInline]


@admin.register(Muestra)
class MuestraAdmin(SimpleHistoryAdmin):
    list_display = ('codigo', 'orden', 'estado', 'created_at')
    list_filter = ('estado',)
    search_fields = ('codigo', 'token_qr', 'orden__numero_correlativo')
    readonly_fields = ('token_qr',)


class SoloLecturaAdmin(admin.ModelAdmin):
    """Las tablas de auditoría no se editan ni se borran, ni siquiera por el administrador."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EventoCustodia)
class EventoCustodiaAdmin(SoloLecturaAdmin):
    list_display = ('fecha_hora', 'muestra', 'tipo', 'estado_anterior', 'estado_nuevo', 'usuario', 'ip_origen')
    list_filter = ('tipo', 'estado_nuevo')
    search_fields = ('muestra__codigo', 'usuario__username', 'observacion')


@admin.register(Informe)
class InformeAdmin(SoloLecturaAdmin):
    list_display = ('orden', 'version', 'fecha_emision', 'emitido_por', 'hash_sha256')
    search_fields = ('orden__numero_correlativo', 'hash_sha256', 'codigo_verificacion')


@admin.register(RegistroAcceso)
class RegistroAccesoAdmin(SoloLecturaAdmin):
    list_display = ('fecha_hora', 'usuario', 'accion', 'objeto_tipo', 'objeto_id', 'ip_origen')
    list_filter = ('accion',)
    search_fields = ('usuario__username', 'ruta', 'objeto_id')


@admin.register(Comentario)
class ComentarioAdmin(admin.ModelAdmin):
    list_display = ('examen', 'user', 'tipo', 'created_at')
    list_filter = ('tipo',)
    search_fields = ('examen__numero_correlativo', 'comentario', 'user__username')


@admin.register(PlantillaPatologo)
class PlantillaPatologoAdmin(admin.ModelAdmin):
    list_display = ('titulo', 'patologo', 'tipo_examen', 'created_at')
    list_filter = ('tipo_examen', 'patologo')
    search_fields = ('titulo', 'texto_predefinido', 'patologo__username')
