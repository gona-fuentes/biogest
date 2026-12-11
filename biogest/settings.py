"""
Configuración de Biogest.

Los valores sensibles (clave secreta, credenciales de base de datos y de
correo) se leen desde variables de entorno o desde un archivo .env que no
se sube al repositorio. Ver .env.example.
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _cargar_env(ruta):
    """Lector mínimo de archivos .env (CLAVE=valor), sin dependencias externas."""
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding='utf-8').splitlines():
        linea = linea.strip()
        if not linea or linea.startswith('#') or '=' not in linea:
            continue
        clave, valor = linea.split('=', 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))


_cargar_env(BASE_DIR / '.env')


def env(clave, defecto=None):
    return os.environ.get(clave, defecto)


def env_bool(clave, defecto=False):
    return str(env(clave, str(defecto))).lower() in ('1', 'true', 'si', 'sí', 'yes')


DEBUG = env_bool('DJANGO_DEBUG', False)

SECRET_KEY = env('DJANGO_SECRET_KEY')
if not SECRET_KEY:
    if DEBUG:
        # Solo para correr en el equipo del desarrollador. El servidor exige su propia clave.
        SECRET_KEY = 'django-insecure-solo-desarrollo-no-usar-en-produccion'
    else:
        raise ImproperlyConfigured(
            'Falta DJANGO_SECRET_KEY. Copie .env.example como .env y complete el valor '
            '(para trabajar en el equipo local basta con DJANGO_DEBUG=True).'
        )

ALLOWED_HOSTS = [h.strip() for h in env('DJANGO_ALLOWED_HOSTS', '127.0.0.1,localhost').split(',') if h.strip()]
if DEBUG and '[::1]' not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append('[::1]')


INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'simple_history',
    'biopsias',
    'usuarios',
    'django_otp',
    'django_otp.plugins.otp_static',
    'django_otp.plugins.otp_totp',
    'two_factor',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django_otp.middleware.OTPMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # Auditoría: usuario e IP en el historial y registro de accesos (Decreto 41 art. 12, Ley 21.459)
    'simple_history.middleware.HistoryRequestMiddleware',
    'biopsias.middleware.RegistroAccesoMiddleware',
    'biogest.middleware.RedirigirUsuariosAutenticadosMiddleware',
]

ROOT_URLCONF = 'biogest.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'biogest.wsgi.application'


# Base de datos: SQLite en desarrollo, PostgreSQL en el servidor (DB_ENGINE=postgresql)
if env('DB_ENGINE', 'sqlite') == 'postgresql':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': env('DB_NAME'),
            'USER': env('DB_USER'),
            'PASSWORD': env('DB_PASSWORD'),
            'HOST': env('DB_HOST', 'localhost'),
            'PORT': env('DB_PORT', '5432'),
            'CONN_MAX_AGE': 60,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]


# Idioma y hora de Chile; fechas en formato DD/MM/AAAA
LANGUAGE_CODE = 'es-cl'
TIME_ZONE = 'America/Santiago'
USE_I18N = True
USE_TZ = True
DATE_INPUT_FORMATS = ['%d/%m/%Y', '%Y-%m-%d']
DATE_FORMAT = 'd/m/Y'
DATETIME_FORMAT = 'd/m/Y H:i'

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
# Estáticos propios del proyecto (hoja de Tailwind compilada). STATIC_ROOT es
# la carpeta de destino de collectstatic y nunca se edita a mano.
STATICFILES_DIRS = [BASE_DIR / 'static']

# Archivos subidos (firmas, consentimientos e informes emitidos)
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

AUTH_USER_MODEL = 'usuarios.User'
LOGIN_URL = 'two_factor:login'
LOGIN_REDIRECT_URL = 'inicio'
LOGOUT_REDIRECT_URL = 'two_factor:login'

# Usuarios autenticados sin el rol requerido van aquí (403), no al login
ACCESO_DENEGADO_URL = '/acceso-denegado/'

# Cierre de sesión tras 10 minutos sin actividad (Ley 21.663, NS-08).
# SESSION_SAVE_EVERY_REQUEST renueva el plazo en cada solicitud.
# En desarrollo se puede alargar con SESSION_COOKIE_AGE en el .env.
SESSION_COOKIE_AGE = int(env('SESSION_COOKIE_AGE', '600'))
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

# Endurecimiento cuando el sitio corre con DEBUG desactivado (servidor).
# En localhost (http://127.0.0.1) estas cookies seguras impedirían iniciar
# sesión, porque el navegador solo las envía por HTTPS.
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    X_FRAME_OPTIONS = 'DENY'

EMAIL_HOST = env('EMAIL_HOST', '')
EMAIL_PORT = int(env('EMAIL_PORT', '465'))
EMAIL_USE_SSL = env_bool('EMAIL_USE_SSL', True)
EMAIL_HOST_USER = env('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER or 'no-responder@localhost'

# Sin servidor de correo configurado (caso típico en el equipo local) el envío
# se imprime en la consola en vez de fallar con un error de conexión.
if EMAIL_HOST:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

# Etiquetas QR de los frascos: tamaño de cada etiqueta en mm (ancho, alto).
# Se define en el .env como ETIQUETA_QR_MM=50x25, que es la etiqueta de 50,8 x 25,4 mm
# del rollo que usa el Servicio. El ancho no debe superar el área imprimible
# del rollo más los 2 mm de margen interno por lado (unos 52 mm en papel de 58 mm y 76 mm en papel de 80 mm).
_etiqueta = env('ETIQUETA_QR_MM', '50x25').lower().split('x')
ETIQUETA_QR_MM = (int(_etiqueta[0]), int(_etiqueta[1]))

# Etapa del recorrido desde la que el patólogo puede diagnosticar y emitir el informe.
# DIAGNOSTICO = láminas entregadas al patólogo (por defecto). Usar MACROSCOPIA si en el
# Servicio la descripción macroscópica la hace el propio patólogo.
BIOGEST_DIAGNOSTICO_DESDE = env('BIOGEST_DIAGNOSTICO_DESDE', 'DIAGNOSTICO').upper()
