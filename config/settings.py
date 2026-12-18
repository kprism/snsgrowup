"""
Django settings for SNSGROWUP.
"""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(DEBUG=(bool, True))
if (BASE_DIR / ".env").exists():
    environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY", default="dev-only-change-before-production")
DEBUG = env.bool("DEBUG", default=True)
ALLOWED_HOSTS = env.list(
    "ALLOWED_HOSTS",
    default=["localhost", "127.0.0.1", ".githubpreview.dev", ".app.github.dev"],
)

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

# GitHub Codespaces 프록시는 브라우저의 공개 app.github.dev 주소를 사용하면서도
# 일부 요청의 Origin을 https://localhost:8000으로 전달할 수 있다. .env에
# CSRF_TRUSTED_ORIGINS가 별도로 정의돼 있어도 필수 개발 Origin을 항상 합친다.
_configured_csrf_origins = env.list("CSRF_TRUSTED_ORIGINS", default=[])
_required_csrf_origins = [
    "http://localhost:8000",
    "https://localhost:8000",
    "http://127.0.0.1:8000",
    "https://127.0.0.1:8000",
    "https://*.app.github.dev",
    "https://*.githubpreview.dev",
]
CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(_configured_csrf_origins + _required_csrf_origins))

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "accounts",
    "social_channels",
    "press_accounts",
    "contents",
    "publishing",
    "growth",
    "analytics",
    "shorts",
    "dashboard",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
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

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", default="snsgrowup"),
        "USER": env("POSTGRES_USER", default="snsgrowup"),
        "PASSWORD": env("POSTGRES_PASSWORD", default="snsgrowup"),
        "HOST": env("POSTGRES_HOST", default="db"),
        "PORT": env("POSTGRES_PORT", default="5432"),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ko-kr"
TIME_ZONE = "Asia/Seoul"
USE_I18N = True
USE_TZ = True

AUTH_USER_MODEL = "accounts.User"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"] if (BASE_DIR / "static").exists() else []

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", default="").rstrip("/")

OPENAI_API_KEY = env("OPENAI_API_KEY", default="")
_configured_openai_model = env("OPENAI_MODEL", default="").strip()
_retired_openai_models = {"gpt-5-mini", "gpt-5-mini-2025-08-07"}
OPENAI_MODEL = (
    "gpt-6.1-terra"
    if not _configured_openai_model or _configured_openai_model in _retired_openai_models
    else _configured_openai_model
)
# Short news copy does not require an expensive reasoning model.
OPENAI_POST_MODEL = env(
    "OPENAI_POST_MODEL",
    default="gpt-6-luna" if not _configured_openai_model or _configured_openai_model in _retired_openai_models else OPENAI_MODEL,
).strip() or "gpt-6-luna"
if OPENAI_POST_MODEL in _retired_openai_models:
    OPENAI_POST_MODEL = "gpt-6-luna"

FACEBOOK_APP_ID = env("FACEBOOK_APP_ID", default=env("META_APP_ID", default=""))
FACEBOOK_APP_SECRET = env("FACEBOOK_APP_SECRET", default=env("META_APP_SECRET", default=""))
FACEBOOK_LOGIN_CONFIG_ID = env(
    "FACEBOOK_LOGIN_CONFIG_ID",
    default=env("META_LOGIN_CONFIG_ID", default=""),
)
FACEBOOK_GRAPH_VERSION = env(
    "FACEBOOK_GRAPH_VERSION",
    default=env("META_GRAPH_VERSION", default="v24.0"),
)
FACEBOOK_OAUTH_SCOPES = env.list(
    "FACEBOOK_OAUTH_SCOPES",
    default=["public_profile"],
)

YOUTUBE_CLIENT_ID = env("YOUTUBE_CLIENT_ID", default="")
YOUTUBE_CLIENT_SECRET = env("YOUTUBE_CLIENT_SECRET", default="")
YOUTUBE_REDIRECT_URI = env("YOUTUBE_REDIRECT_URI", default="")
YOUTUBE_OAUTH_SCOPES = env.list(
    "YOUTUBE_OAUTH_SCOPES",
    default=[
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/youtube.upload",
    ],
)

CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="redis://redis:6379/0")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default="redis://redis:6379/1")
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 900
CELERY_TASK_SOFT_TIME_LIMIT = 840
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
