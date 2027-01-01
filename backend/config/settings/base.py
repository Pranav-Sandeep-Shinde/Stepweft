"""Shared Django settings for the Stepweft backend."""

from pathlib import Path

import environ


# backend/ is the common root for settings and the local .env file.
BASE_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BASE_DIR / ".env"

env = environ.Env()

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "modules.identity.apps.IdentityConfig",
    "modules.organizations.apps.OrganizationsConfig",
    "modules.workflows.apps.WorkflowsConfig",
    "modules.executions.apps.ExecutionsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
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

WSGI_APPLICATION = "config.wsgi.application"

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

# The MVP API is consumed by the same-origin browser editor, so session auth
# is the default. Tenant and role enforcement lives in the organization service.
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
}

CORS_ALLOW_CREDENTIALS = True

def execution_settings(environment):
    """Execution flags read from .env; re-resolved after read_env in settings modules."""
    return {
        "STEPWEFT_ASYNC_EXECUTIONS": environment.bool("STEPWEFT_ASYNC_EXECUTIONS", default=False),
        "STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS": environment.int(
            "STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS", default=300
        ),
        "STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS": environment.int(
            "STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS", default=3
        ),
        "STEPWEFT_RECONCILE_ON_STARTUP": environment.bool("STEPWEFT_RECONCILE_ON_STARTUP", default=True),
    }


globals().update(execution_settings(env))


def celery_settings(environment):
    return {
        "CELERY_BROKER_URL": environment("CELERY_BROKER_URL", default="redis://127.0.0.1:6379/0"),
        "CELERY_RESULT_BACKEND": environment("CELERY_RESULT_BACKEND", default="redis://127.0.0.1:6379/1"),
        "CELERY_TASK_SERIALIZER": "json",
        "CELERY_RESULT_SERIALIZER": "json",
        "CELERY_ACCEPT_CONTENT": ["json"],
        "CELERY_TASK_TRACK_STARTED": True,
        "CELERY_TASK_TIME_LIMIT": environment.int("CELERY_TASK_TIME_LIMIT", default=300),
    }


globals().update(celery_settings(env))


def email_settings(environment):
    """Email delivery settings shared by local, test, and production.

    The default console backend makes email nodes useful without external SMTP
    credentials. Deployments can switch to SMTP or file-based delivery purely
    through environment variables.
    """
    backend = environment(
        "EMAIL_BACKEND",
        default="django.core.mail.backends.console.EmailBackend",
    )
    file_path = environment("EMAIL_FILE_PATH", default="")
    if backend.endswith("filebased.EmailBackend") and file_path:
        Path(file_path).mkdir(parents=True, exist_ok=True)
    return {
        "EMAIL_BACKEND": backend,
        "EMAIL_FILE_PATH": file_path,
        "DEFAULT_FROM_EMAIL": environment(
            "DEFAULT_FROM_EMAIL",
            default="Stepweft <no-reply@stepweft.local>",
        ),
        "EMAIL_HOST": environment("EMAIL_HOST", default=""),
        "EMAIL_PORT": environment.int("EMAIL_PORT", default=587),
        "EMAIL_HOST_USER": environment("EMAIL_HOST_USER", default=""),
        "EMAIL_HOST_PASSWORD": environment("EMAIL_HOST_PASSWORD", default=""),
        "EMAIL_USE_TLS": environment.bool("EMAIL_USE_TLS", default=True),
        "EMAIL_USE_SSL": environment.bool("EMAIL_USE_SSL", default=False),
        "EMAIL_TIMEOUT": environment.int("EMAIL_TIMEOUT", default=10),
    }


globals().update(email_settings(env))
