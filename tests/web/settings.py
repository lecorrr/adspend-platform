"""The app's settings for the tests and the type checker: the real settings module, with every
ADSPEND_WEB_ value set here, so neither the environment nor a .env changes what the tests see.

The database comes from ADSPEND_TEST_DATABASE_URL; pytest-django creates a test_ database next
to the one it names and drops it afterwards.
"""

import os

_NO_DATABASE = "postgresql://adspend@127.0.0.1:1/no-test-database"

os.environ.update(
    {
        "ADSPEND_WEB_SECRET_KEY": "tests-only-" + "k" * 60,
        "ADSPEND_WEB_DATABASE_URL": os.environ.get("ADSPEND_TEST_DATABASE_URL", _NO_DATABASE),
        "ADSPEND_WEB_ALLOWED_HOSTS": "testserver,localhost",
        "ADSPEND_WEB_HTTPS": "false",
        "ADSPEND_WEB_DEBUG": "false",
        "ADSPEND_WEB_PROXIES": "0",
        "ADSPEND_WEB_API_AUDIENCE": "",
        "ADSPEND_WEB_API_CALLERS": "",
        "ADSPEND_WEB_API_TOKEN": "",
        "ADSPEND_WEB_STATIC_MANIFEST": "false",
        # The assistant is not set up unless a test sets it up.
        "ADSPEND_WEB_ASSISTANT_MCP_URL": "",
        "ADSPEND_WEB_ASSISTANT_MCP_AUDIENCE": "",
        "ADSPEND_WEB_GEMINI_API_KEY": "",
        "ADSPEND_WEB_GEMINI_MODEL": "gemini-3.5-flash-lite",
        "ADSPEND_WEB_GEMINI_THINKING": "low",
        "ADSPEND_WEB_ASSISTANT_DAILY_QUESTIONS": "30",
        "ADSPEND_WEB_ASSISTANT_DAILY_TOTAL": "150",
        # Alerts stay on the pages unless a test sends them.
        "ADSPEND_WEB_ALERTS_SECRET": "",
        "ADSPEND_WEB_ALERTS_URL": "http://127.0.0.1:5678/webhook/adspend-alerts",
    }
)

from adspend.web.settings import *  # noqa: E402, F403

# Each test's connections close when it is done, so pytest-django can drop the test database:
# requests the job's client sends through Django's ASGI handler run on another thread.
DATABASES["default"]["CONN_MAX_AGE"] = 0  # noqa: F405
