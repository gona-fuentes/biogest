from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from two_factor.urls import urlpatterns as tf_urls

from biopsias.views import acceso_denegado

urlpatterns = [
    path('admin/', admin.site.urls),
    path('acceso-denegado/', acceso_denegado, name='acceso_denegado'),

    # 2FA Rutas (Envuelto correctamente en su path)
    path('', include(tf_urls)),
    
    # Rutas de Autenticación y Usuarios
    path('', include('usuarios.urls')),
    
    # Rutas Médicas y de Biopsias
    path('biopsias/', include('biopsias.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)