import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

load_dotenv()


def _env_bool(name, default=False):
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _env_list(name):
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_str(name, default=""):
    raw = os.getenv(name)
    return raw if raw else default


def _env_int(name, default):
    raw = os.getenv(name)
    return int(raw) if raw else default


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "django-insecure")
DEBUG = _env_bool("DEBUG", False)

ALLOWED_HOSTS = ["*"]
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "tabby.app",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "tabby.middleware.TokenMiddleware",
]

ROOT_URLCONF = "tabby.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "tabby" / "app" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "tabby.app.context_processors.theme",
            ],
        },
    },
]

WSGI_APPLICATION = "tabby.wsgi.application"

DATABASES = {"default": dj_database_url.config(conn_max_age=600)}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

AUTH_USER_MODEL = "app.User"

REST_FRAMEWORK = {"DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",)}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_L10N = True
USE_TZ = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "%(levelname)s %(message)s"}},
    "handlers": {
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "loggers": {
        "": {
            "handlers": ["console"],
            "propagate": False,
            "level": "INFO",
        },
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CSRF_USE_SESSIONS = False
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_NAME = "XSRF-TOKEN"
CSRF_HEADER_NAME = "HTTP_X_XSRF_TOKEN"

# Set SECURE_COOKIES=True in production (behind HTTPS) so session and
# CSRF cookies are only sent over TLS. Leave unset in local dev.
if _env_bool("SECURE_COOKIES", False):
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_SECURE = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "public"
TABBY_DEFAULT_PALETTE = _env_str("TABBY_DEFAULT_PALETTE", "tabby")
WEB_UI_ENABLED = _env_bool("WEB_UI_ENABLED", False)
WEB_UI_SHOW_DJANGO_ADMIN = _env_bool("WEB_UI_SHOW_DJANGO_ADMIN", False)

# ---- OpenID Connect (opt-in; completely inactive when OIDC_ENABLED is False) ----
OIDC_ENABLED = _env_bool("OIDC_ENABLED", False)
OIDC_PROVIDER_NAME = _env_str("OIDC_PROVIDER_NAME", "SSO")
OIDC_ONLY_LOGIN = _env_bool("OIDC_ONLY_LOGIN", False)

OIDC_DISCOVERY_URL = _env_str("OIDC_DISCOVERY_URL")
OIDC_DISCOVERY_CACHE_TTL = _env_int("OIDC_DISCOVERY_CACHE_TTL", 3600)
OIDC_ISSUER = _env_str("OIDC_ISSUER")

OIDC_RP_CLIENT_ID = _env_str("OIDC_CLIENT_ID")
OIDC_RP_CLIENT_SECRET = _env_str("OIDC_CLIENT_SECRET")
OIDC_RP_SIGN_ALGO = _env_str("OIDC_SIGN_ALGO", "RS256")
OIDC_RP_SCOPES = _env_str("OIDC_SCOPES", "openid email profile")

OIDC_OP_AUTHORIZATION_ENDPOINT = _env_str("OIDC_AUTHORIZATION_ENDPOINT")
OIDC_OP_TOKEN_ENDPOINT = _env_str("OIDC_TOKEN_ENDPOINT")
OIDC_OP_USER_ENDPOINT = _env_str("OIDC_USERINFO_ENDPOINT")
OIDC_OP_JWKS_ENDPOINT = _env_str("OIDC_JWKS_ENDPOINT")
OIDC_OP_END_SESSION_ENDPOINT = _env_str("OIDC_END_SESSION_ENDPOINT")

OIDC_USE_PKCE = _env_bool("OIDC_USE_PKCE", True)
OIDC_PKCE_CODE_CHALLENGE_METHOD = "S256"
OIDC_USE_NONCE = True
OIDC_VERIFY_SSL = _env_bool("OIDC_VERIFY_SSL", True)
OIDC_TIMEOUT = _env_int("OIDC_TIMEOUT", 10)

OIDC_MATCH_CLAIM = _env_str("OIDC_MATCH_CLAIM", "preferred_username")
OIDC_USER_FIELD = _env_str(
    "OIDC_USER_FIELD", "email" if OIDC_MATCH_CLAIM == "email" else "username"
)
OIDC_CREATE_USER = _env_bool("OIDC_CREATE_USER", False)

OIDC_GROUPS_CLAIM = _env_str("OIDC_GROUPS_CLAIM", "groups")
OIDC_STAFF_GROUPS = _env_list("OIDC_STAFF_GROUPS")
OIDC_SUPERUSER_GROUPS = _env_list("OIDC_SUPERUSER_GROUPS")

OIDC_PROVIDER_LOGOUT = _env_bool("OIDC_PROVIDER_LOGOUT", bool(OIDC_OP_END_SESSION_ENDPOINT))
OIDC_STORE_ACCESS_TOKEN = False
OIDC_STORE_ID_TOKEN = OIDC_PROVIDER_LOGOUT
OIDC_REDIRECT_ALLOWED_HOSTS = _env_list("OIDC_REDIRECT_ALLOWED_HOSTS")

OIDC_OP_LOGOUT_URL_METHOD = "tabby.app.oidc.provider_logout_url"
OIDC_CALLBACK_CLASS = "tabby.app.oidc.TabbyOIDCAuthenticationCallbackView"
OIDC_AUTHENTICATE_CLASS = "tabby.app.oidc.TabbyOIDCAuthenticationRequestView"

if OIDC_ENABLED:
    INSTALLED_APPS.append("mozilla_django_oidc")
    AUTHENTICATION_BACKENDS = ["tabby.app.oidc.TabbyOIDCBackend"]
    if not OIDC_ONLY_LOGIN:
        AUTHENTICATION_BACKENDS.append("django.contrib.auth.backends.ModelBackend")
    LOGIN_REDIRECT_URL = "/sync/" if WEB_UI_ENABLED else "/admin/"
    LOGOUT_REDIRECT_URL = "/oidc/logged-out/"
elif WEB_UI_ENABLED:
    LOGIN_REDIRECT_URL = "/sync/"
