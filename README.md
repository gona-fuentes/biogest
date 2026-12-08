# Biogest

Prototipo de trazabilidad de biopsias para el Servicio de Anatomía Patológica
del Hospital San Juan de Dios de Curicó. Django 6.0 (patrón MVT), Tailwind CSS,
WeasyPrint y django-simple-history.

## Puesta en marcha (desarrollo)

```bash
python -m venv venv
venv\Scripts\activate            # Windows
pip install -r requirements.txt
copy .env.example .env           # completar los valores
python manage.py migrate
python manage.py runserver
```

El sitio queda en http://127.0.0.1:8000/.

La configuración sensible (clave secreta, base de datos, correo) se lee del
archivo `.env`, que no se sube al repositorio.

En el equipo local el `.env` debe llevar `DJANGO_DEBUG=True`. Con DEBUG
desactivado Django marca las cookies de sesión como "secure" y el navegador
solo las envía por HTTPS, de modo que el inicio de sesión queda en un ciclo sin
fin en `http://127.0.0.1`. Tampoco se sirven los archivos de `media/` ni los
estáticos del panel de administración. Esos ajustes son los que corresponden al
servidor, no al escritorio.

Los PDF se generan con WeasyPrint, que en Windows necesita las bibliotecas
GTK del sistema. Si no están instaladas el sitio funciona igual y solo falla la
emisión de informes y consentimientos, con un mensaje que lo indica; para
habilitarla hay que instalar *GTK3 Runtime Environment* y volver a abrir la
consola.

Si el `.env` no define `EMAIL_HOST`, los correos no se envían: se imprimen en la
consola de `runserver`, lo que permite probar el envío del informe sin un
servidor SMTP.

## Hoja de estilos

La interfaz usa Tailwind CSS compilado dentro del proyecto, en
`static/css/biogest.css`. Antes se cargaba el compilador desde
`cdn.tailwindcss.com`, que la red del hospital corta: la hoja nunca llegaba al
navegador y el sitio se veía sin estilos. Compilada localmente, la interfaz no
depende de ningún servicio externo.

La hoja ya viene generada y no hay que hacer nada para verla. Solo hay que
regenerarla al agregar clases de Tailwind nuevas en las plantillas, lo que
requiere Node.js:

```bash
npm install
npm run css          # npm run css:watch para recompilar al guardar
```

Los colores de la paleta (`clinica`, `patologia`, `darkbg`, `critico`) están en
`tailwind.config.js`. El archivo `static/css/entrada.css` es la entrada de la
compilación; `biogest.css` se reemplaza en cada build y no debe editarse a mano.

Antes de publicar en el servidor hay que recoger los estáticos:

```bash
python manage.py collectstatic
```

## Modelo de datos principal

| Entidad | Qué representa |
|---|---|
| Paciente | Datos demográficos, con nombre social (Circular N° 21) |
| OrdenClinica | Solicitud de estudio; agrupa una o más muestras |
| Muestra | Frasco físico, identificado por un token QR opaco |
| EventoCustodia | Cada recepción, verificación, traspaso o discrepancia (solo inserción) |
| Informe | PDF emitido en el servidor con su huella SHA-256 (solo inserción, versionado) |
| RegistroAcceso | Consultas a fichas, órdenes e informes (Decreto 41, art. 12) |

Paciente, OrdenClinica y Muestra guardan además un historial de cambios con
usuario, IP y fecha y hora exactas.

## Pruebas

```bash
python manage.py test
```

## Indicador IG-05 (integridad de informes)

```bash
python manage.py verificar_informes
```

Recalcula la huella SHA-256 de cada informe guardado y la compara con la
registrada al emitirlo.
