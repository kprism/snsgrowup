from .settings import *

DEBUG = False
SECRET_KEY = env("SECRET_KEY")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=[".run.app"])
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=["https://*.run.app"])
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
USE_X_FORWARDED_HOST = False
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")
DATABASES["default"]["HOST"] = env("POSTGRES_HOST")
DATABASES["default"]["PASSWORD"] = env("POSTGRES_PASSWORD")

# Manual uploads run in an authenticated web request, without Redis/Celery.
WEB_SNS_PUBLISH = True
WEB_FACEBOOK_PUBLISH = True
