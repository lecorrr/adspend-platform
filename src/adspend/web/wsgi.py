"""The WSGI application gunicorn serves: gunicorn adspend.web.wsgi."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adspend.web.settings")

application = get_wsgi_application()
