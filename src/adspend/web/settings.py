"""Django's settings, built from the ADSPEND_WEB_ variables in adspend.web.config.

Production values are the defaults: HTTPS only, debug off, a strict Content Security Policy.
A local server turns HTTPS off with ADSPEND_WEB_HTTPS=false.
"""

from datetime import timedelta
from pathlib import Path

import django_stubs_ext
from django.utils.csp import CSP

from adspend.web.config import database_from_url, load_web_settings

# ModelAdmin[Client] and the like, as the types are written, work at run time too.
django_stubs_ext.monkeypatch()

_web = load_web_settings()
_scheme = "https" if _web.https else "http"

BASE_DIR = Path(__file__).resolve().parent

SECRET_KEY = _web.secret_key.get_secret_value()
DEBUG = _web.debug
ALLOWED_HOSTS = list(_web.allowed_hosts)
CSRF_TRUSTED_ORIGINS = [f"{_scheme}://{host}" for host in ALLOWED_HOSTS]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "axes",
    "adspend.web.clients",
    "adspend.web.pacing",
    # Last: the roles take its permissions, so its post_migrate has to come after the others'.
    "adspend.web.assistant",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Last, as django-axes asks: it turns a locked-out sign-in into its own response.
    "axes.middleware.AxesMiddleware",
]

AUTHENTICATION_BACKENDS = [
    # First, so a locked-out username and address are refused before a password is checked.
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

ROOT_URLCONF = "adspend.web.urls"
WSGI_APPLICATION = "adspend.web.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {"default": database_from_url(_web.database_url.get_secret_value())}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Argon2id with OWASP's minimum cost; PBKDF2 only checks passwords hashed before a change.
PASSWORD_HASHERS = [
    "adspend.web.hashers.Argon2idHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
# NIST SP 800-63B-4: long passwords, no composition rules, no common or similar ones.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 15},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

LANGUAGE_CODE = "en"
TIME_ZONE = "Europe/Kyiv"
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
# The app's own stylesheet; the admin's files come with Django.
STATICFILES_DIRS = [BASE_DIR / "static"]
# The image collects the files with a manifest of hashed names, served for a year. Without one
# (a local server, the tests) WhiteNoise serves them straight from the app's folders.
STATIC_ROOT = _web.static_root if _web.static_manifest else None
WHITENOISE_USE_FINDERS = not _web.static_manifest
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "whitenoise.storage.CompressedManifestStaticFilesStorage"
            if _web.static_manifest
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        )
    },
}

# A working day's session; signing out or changing the password ends it on the server.
SESSION_COOKIE_AGE = int(timedelta(hours=12).total_seconds())
SESSION_COOKIE_SECURE = _web.https
CSRF_COOKIE_SECURE = _web.https
CSRF_COOKIE_HTTPONLY = True
SECURE_SSL_REDIRECT = _web.https
# The container's own health check comes over plain HTTP from inside Cloud Run.
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
SECURE_HSTS_SECONDS = int(timedelta(days=365).total_seconds()) if _web.https else 0
# Cloud Run's front end terminates TLS and says so in this header; trusted only behind a proxy.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if _web.proxies else None
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF],
    # The admin sets a few style attributes; no page here runs inline script.
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
    "img-src": [CSP.SELF, "data:"],
    "form-action": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
    "base-uri": [CSP.NONE],
    "object-src": [CSP.NONE],
}

# Five failed sign-ins for one username from one address lock that pair out for 15 minutes.
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_CLIENT_IP_CALLABLE = "adspend.web.clients.access.client_ip"
AXES_LOCKOUT_TEMPLATE = "registration/locked_out.html"

# Read by the app's own code, at request time.
ADSPEND_PROXIES = _web.proxies
ADSPEND_API_AUDIENCE = _web.api_audience
ADSPEND_API_CALLERS = frozenset(_web.api_callers)
ADSPEND_API_TOKEN = _web.api_token.get_secret_value()
ADSPEND_ASSISTANT = _web.assistant()
ADSPEND_ALERTS = _web.alerts()
ADSPEND_DATA_DUE = _web.data_due

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    # Their line for each request carries its URL, and a Telegram bot's URL carries its token.
    "loggers": {"httpx": {"level": "WARNING"}, "httpx2": {"level": "WARNING"}},
}
