import sys

import pytest


def reload_settings(monkeypatch, **env):
    # Neutralize the .env file so tests aren't polluted by what's on disk.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)
    for k, v in env.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    # Drop the cached module so conditionally-defined attributes from
    # a previous test don't leak into this one.
    sys.modules.pop("tabby.settings", None)
    import tabby.settings as s

    return s


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("True", True),
        ("true", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("False", False),
        ("false", False),
        ("0", False),
        ("no", False),
        ("", False),
        ("anything-else", False),
    ],
)
def test_debug_parsing(monkeypatch, value, expected):
    s = reload_settings(
        monkeypatch,
        DEBUG=value,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    assert s.DEBUG is expected


def test_debug_default_is_false(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DEBUG=None,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    assert s.DEBUG is False


def test_secret_key_falls_back_to_insecure_default(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY=None,
        DEBUG="False",
        DATABASE_URL="sqlite:///:memory:",
    )
    assert s.SECRET_KEY == "django-insecure"


def test_secure_proxy_ssl_header_is_set(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    # Required so request.is_secure() trusts the X-Forwarded-Proto
    # header set by Caddy.
    assert s.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")


def test_secure_cookies_flag_turns_on_both(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        SECURE_COOKIES="True",
    )
    assert s.CSRF_COOKIE_SECURE is True
    assert s.SESSION_COOKIE_SECURE is True


def test_secure_cookies_default_is_off(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        SECURE_COOKIES=None,
    )
    assert getattr(s, "CSRF_COOKIE_SECURE", False) is False
    assert getattr(s, "SESSION_COOKIE_SECURE", False) is False


def test_cors_headers_app_and_middleware_removed(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    assert "corsheaders" not in s.INSTALLED_APPS
    assert "corsheaders.middleware.CorsMiddleware" not in s.MIDDLEWARE


def test_token_middleware_is_active(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    assert "tabby.middleware.TokenMiddleware" in s.MIDDLEWARE


def test_only_json_renderer_is_configured(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    renderers = s.REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"]
    assert renderers == ("rest_framework.renderers.JSONRenderer",)


def test_database_url_drives_engine(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
    )
    assert s.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3"


def test_oidc_is_disabled_by_default(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        OIDC_ENABLED=None,
    )
    assert s.OIDC_ENABLED is False
    assert "mozilla_django_oidc" not in s.INSTALLED_APPS
    assert not hasattr(s, "AUTHENTICATION_BACKENDS")
    assert not hasattr(s, "LOGOUT_REDIRECT_URL")
    assert s.OIDC_CREATE_USER is False
    assert s.OIDC_USE_PKCE is True
    assert s.OIDC_MATCH_CLAIM == "preferred_username"
    assert s.OIDC_USER_FIELD == "username"
    assert s.OIDC_STAFF_GROUPS == []
    assert s.OIDC_SUPERUSER_GROUPS == []
    assert s.OIDC_PROVIDER_LOGOUT is False


def test_oidc_enabled_configures_app_and_backends(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        OIDC_ENABLED="True",
        OIDC_ONLY_LOGIN="False",
        OIDC_MATCH_CLAIM="email",
        OIDC_STAFF_GROUPS="staff, ops",
        OIDC_SUPERUSER_GROUPS="admins",
        OIDC_END_SESSION_ENDPOINT="https://idp.example/logout",
    )
    assert s.OIDC_ENABLED is True
    assert "mozilla_django_oidc" in s.INSTALLED_APPS
    assert s.AUTHENTICATION_BACKENDS == [
        "tabby.app.oidc.TabbyOIDCBackend",
        "django.contrib.auth.backends.ModelBackend",
    ]
    assert s.OIDC_USER_FIELD == "email"
    assert s.OIDC_STAFF_GROUPS == ["staff", "ops"]
    assert s.OIDC_SUPERUSER_GROUPS == ["admins"]
    assert s.OIDC_PROVIDER_LOGOUT is True
    assert s.OIDC_STORE_ID_TOKEN is True


def test_oidc_only_login_drops_model_backend(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        OIDC_ENABLED="True",
        OIDC_ONLY_LOGIN="True",
    )
    assert s.AUTHENTICATION_BACKENDS == ["tabby.app.oidc.TabbyOIDCBackend"]


def test_default_palette_setting(monkeypatch):
    s = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        TABBY_DEFAULT_PALETTE=None,
    )
    assert s.TABBY_DEFAULT_PALETTE == "tabby"

    s2 = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        TABBY_DEFAULT_PALETTE="nord",
    )
    assert s2.TABBY_DEFAULT_PALETTE == "nord"


def test_web_ui_enabled_setting(monkeypatch):
    s_off = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        WEB_UI_ENABLED=None,
        WEB_UI_SHOW_DJANGO_ADMIN=None,
        OIDC_ENABLED=None,
    )
    assert s_off.WEB_UI_ENABLED is False
    assert s_off.WEB_UI_SHOW_DJANGO_ADMIN is False

    s_admin_link = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        WEB_UI_SHOW_DJANGO_ADMIN="True",
    )
    assert s_admin_link.WEB_UI_SHOW_DJANGO_ADMIN is True

    s_on = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        WEB_UI_ENABLED="True",
        OIDC_ENABLED="False",
    )
    assert s_on.WEB_UI_ENABLED is True
    assert s_on.LOGIN_REDIRECT_URL == "/sync/"

    s_both = reload_settings(
        monkeypatch,
        DJANGO_SECRET_KEY="t",
        DATABASE_URL="sqlite:///:memory:",
        WEB_UI_ENABLED="True",
        OIDC_ENABLED="True",
    )
    assert s_both.LOGIN_REDIRECT_URL == "/sync/"
