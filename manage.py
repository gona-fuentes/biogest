#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def main():
    """Run administrative tasks."""
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'biogest.settings')

    # Sin archivo .env y sin variables de entorno, las órdenes lanzadas desde
    # manage.py (runserver, test, migrate) corren en modo desarrollo. El
    # servidor no usa este archivo: entra por wsgi.py con su propio .env, de
    # modo que la configuración endurecida de producción no se ve afectada.
    if not (BASE_DIR / '.env').exists() and 'DJANGO_DEBUG' not in os.environ:
        os.environ['DJANGO_DEBUG'] = 'True'

    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == '__main__':
    main()
