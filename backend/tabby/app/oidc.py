import logging
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from django.conf import settings
from django.contrib import admin, auth
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, SuspiciousOperation
from django.http import HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import render, resolve_url
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from mozilla_django_oidc.auth import OIDCAuthenticationBackend
from mozilla_django_oidc.utils import import_from_settings
from mozilla_django_oidc.views import (
    OIDCAuthenticationCallbackView,
    OIDCAuthenticationRequestView,
    OIDCLogoutView,
    get_next_url,
)

LOGGER = logging.getLogger(__name__)

_DISCOVERY_MAP = {
    "OIDC_OP_AUTHORIZATION_ENDPOINT": "authorization_endpoint",
    "OIDC_OP_TOKEN_ENDPOINT": "token_endpoint",
    "OIDC_OP_USER_ENDPOINT": "userinfo_endpoint",
    "OIDC_OP_JWKS_ENDPOINT": "jwks_uri",
    "OIDC_OP_END_SESSION_ENDPOINT": "end_session_endpoint",
    "OIDC_ISSUER": "issuer",
}

_DISCOVERY_OPTIONAL = {
    "OIDC_OP_USER_ENDPOINT",
    "OIDC_OP_END_SESSION_ENDPOINT",
    "OIDC_ISSUER",
}

_USERNAME_SANITIZE_RE = re.compile(r"[^\w.@+-]+")


def normalize_discovery_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if "/.well-known/openid-configuration" not in cleaned:
        cleaned = f"{cleaned.rstrip('/')}/.well-known/openid-configuration"
    return cleaned


def get_discovery_document() -> dict:
    url = normalize_discovery_url(getattr(settings, "OIDC_DISCOVERY_URL", ""))
    if not url:
        return {}

    cache_key = f"tabby_oidc_discovery:{url}"
    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        return cached

    try:
        response = requests.get(
            url,
            verify=getattr(settings, "OIDC_VERIFY_SSL", True),
            timeout=getattr(settings, "OIDC_TIMEOUT", 10),
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ImproperlyConfigured(
            f"Failed to fetch OIDC discovery document from {url}: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise ImproperlyConfigured(f"OIDC discovery document at {url} is not a JSON object.")

    ttl = getattr(settings, "OIDC_DISCOVERY_CACHE_TTL", 3600)
    cache.set(cache_key, data, timeout=ttl)
    return data


def resolve_oidc_setting(attr: str, *default):
    if attr in _DISCOVERY_MAP:
        explicit = getattr(settings, attr, None)
        if explicit:
            return explicit

        discovery = get_discovery_document()
        discovered = discovery.get(_DISCOVERY_MAP[attr])
        if discovered:
            return discovered

        if default:
            return default[0]
        if attr in _DISCOVERY_OPTIONAL:
            return ""
        raise ImproperlyConfigured(
            f"Missing required OIDC setting {attr!r} "
            "(neither explicitly configured nor present in discovery)."
        )

    return import_from_settings(attr, *default)


def _is_safe_redirect_url(request, url: str | None) -> bool:
    if not url:
        return False
    allowed_hosts = list(getattr(settings, "OIDC_REDIRECT_ALLOWED_HOSTS", []))
    allowed_hosts.append(request.get_host())
    return url_has_allowed_host_and_scheme(
        url=url,
        allowed_hosts=allowed_hosts,
        require_https=getattr(settings, "OIDC_REDIRECT_REQUIRE_HTTPS", request.is_secure()),
    )


def _append_query_params(url: str, extra: dict[str, str]) -> str:
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query.extend(extra.items())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _logout_landing_url() -> str:
    return resolve_url(getattr(settings, "LOGOUT_REDIRECT_URL", None) or reverse("oidc_logged_out"))


def provider_logout_url(request) -> str:
    fallback = _logout_landing_url()
    if not getattr(settings, "OIDC_PROVIDER_LOGOUT", False):
        return fallback
    if not request.session.get("oidc_authenticated"):
        return fallback

    end_session = resolve_oidc_setting("OIDC_OP_END_SESSION_ENDPOINT", "")
    if not end_session:
        return fallback

    post_logout_uri = request.build_absolute_uri(fallback)
    params = {"post_logout_redirect_uri": post_logout_uri}

    id_token = request.session.get("oidc_id_token")
    if id_token:
        params["id_token_hint"] = id_token
    elif getattr(settings, "OIDC_RP_CLIENT_ID", ""):
        params["client_id"] = settings.OIDC_RP_CLIENT_ID

    return _append_query_params(end_session, params)


class TabbyOIDCBackend(OIDCAuthenticationBackend):
    """OIDC backend with discovery support, stable (issuer, sub) linking,
    configurable claim mapping, optional auto-provisioning, and group role sync."""

    @staticmethod
    def get_settings(attr, *args):
        return resolve_oidc_setting(attr, *args)

    def verify_token(self, token, **kwargs):
        payload = super().verify_token(token, **kwargs)

        aud = payload.get("aud")
        client_id = self.OIDC_RP_CLIENT_ID
        aud_valid = aud == client_id or (isinstance(aud, list) and client_id in aud)
        if not aud_valid:
            raise SuspiciousOperation("JWT audience verification failed.")

        expected_issuer = self.get_settings("OIDC_ISSUER", "")
        if expected_issuer and payload.get("iss") != expected_issuer:
            raise SuspiciousOperation("JWT issuer verification failed.")

        if not payload.get("sub") or not isinstance(payload.get("sub"), str):
            raise SuspiciousOperation("JWT missing valid sub claim.")

        return payload

    def get_userinfo(self, access_token, id_token, payload):
        if self.OIDC_OP_USER_ENDPOINT:
            user_info = super().get_userinfo(access_token, id_token, payload)
            if "sub" in user_info and user_info["sub"] != payload.get("sub"):
                raise SuspiciousOperation("UserInfo sub claim does not match ID token sub.")
        else:
            user_info = {}

        merged = {**payload, **user_info}
        merged["sub"] = payload["sub"]
        if payload.get("iss"):
            merged["iss"] = payload["iss"]
        else:
            merged.setdefault("iss", self.get_settings("OIDC_ISSUER", ""))
        return merged

    def verify_claims(self, claims):
        return bool(claims.get("sub") and claims.get("iss"))

    def describe_user_by_claims(self, claims):
        return f"sub {claims.get('sub')}"

    def filter_users_by_claims(self, claims):
        issuer = claims.get("iss")
        sub = claims.get("sub")
        if not issuer or not sub:
            return self.UserModel.objects.none()

        # 1. Prefer the stable (issuer, sub) link once established.
        linked = self.UserModel.objects.filter(oidc_issuer=issuer, oidc_sub=sub)
        if linked.exists():
            return linked

        # 2. First-time match against an unlinked local account by configured claim.
        match_claim = self.get_settings("OIDC_MATCH_CLAIM", "preferred_username")
        default_field = "email" if match_claim == "email" else "username"
        user_field = self.get_settings("OIDC_USER_FIELD", default_field)
        if user_field not in ("username", "email"):
            raise ImproperlyConfigured(
                f"OIDC_USER_FIELD must be 'username' or 'email', got {user_field!r}."
            )

        claim_value = claims.get(match_claim)
        if not claim_value or not isinstance(claim_value, str):
            return self.UserModel.objects.none()

        lookup = f"{user_field}__iexact" if user_field == "email" else user_field
        return self.UserModel.objects.filter(oidc_sub__isnull=True, **{lookup: claim_value})

    def _sync_role_flags(self, user, claims) -> bool:
        staff_groups = set(self.get_settings("OIDC_STAFF_GROUPS", []))
        super_groups = set(self.get_settings("OIDC_SUPERUSER_GROUPS", []))
        if not staff_groups and not super_groups:
            return False

        groups_claim = self.get_settings("OIDC_GROUPS_CLAIM", "groups")
        raw_groups = claims.get(groups_claim)
        if isinstance(raw_groups, (list, tuple, set)):
            user_groups = {g for g in raw_groups if isinstance(g, str)}
        else:
            user_groups = set()

        changed = False
        if super_groups:
            new_super = bool(user_groups & super_groups)
            if user.is_superuser != new_super:
                user.is_superuser = new_super
                changed = True

        if staff_groups:
            new_staff = bool(user_groups & (staff_groups | super_groups))
            if user.is_staff != new_staff:
                user.is_staff = new_staff
                changed = True
        elif super_groups and user.is_superuser and not user.is_staff:
            user.is_staff = True
            changed = True

        return changed

    def _generate_unique_username(self, claims) -> str:
        raw = claims.get("preferred_username") or claims.get("email") or claims["sub"]
        base = _USERNAME_SANITIZE_RE.sub("_", str(raw)).strip("_") or "oidc_user"
        base = base[:140]
        candidate = base
        counter = 1
        while self.UserModel.objects.filter(username=candidate).exists():
            suffix = f"_{counter}"
            candidate = f"{base[: 150 - len(suffix)]}{suffix}"
            counter += 1
        return candidate

    def create_user(self, claims):
        username = self._generate_unique_username(claims)
        email = claims.get("email") or ""
        user = self.UserModel.objects.create_user(
            username=username,
            email=email,
            password=None,
            oidc_issuer=claims["iss"],
            oidc_sub=claims["sub"],
        )
        if self._sync_role_flags(user, claims):
            user.save()
        return user

    def update_user(self, user, claims):
        changed = False
        if not user.oidc_sub:
            user.oidc_issuer = claims["iss"]
            user.oidc_sub = claims["sub"]
            changed = True
        if self._sync_role_flags(user, claims):
            changed = True
        if changed:
            user.save()
        return user


class TabbyOIDCAuthenticationRequestView(OIDCAuthenticationRequestView):
    @staticmethod
    def get_settings(attr, *args):
        return resolve_oidc_setting(attr, *args)


class TabbyOIDCAuthenticationCallbackView(OIDCAuthenticationCallbackView):
    @staticmethod
    def get_settings(attr, *args):
        return resolve_oidc_setting(attr, *args)

    @property
    def success_url(self):
        next_url = self.request.session.pop("oidc_login_next", None)
        fallback_non_staff = (
            reverse("portal_home")
            if getattr(settings, "WEB_UI_ENABLED", False)
            else reverse("oidc_self_service_token")
        )
        if next_url and _is_safe_redirect_url(self.request, next_url):
            if next_url.startswith("/admin") and not self.user.is_staff:
                return fallback_non_staff
            return next_url
        if getattr(settings, "WEB_UI_ENABLED", False):
            return reverse("portal_home")
        if self.user.is_staff:
            return resolve_url(self.get_settings("LOGIN_REDIRECT_URL", "/admin/"))
        return reverse("oidc_self_service_token")

    def login_success(self):
        request_user = getattr(self.request, "user", None)
        if not request_user or not request_user.is_authenticated or request_user != self.user:
            auth.login(self.request, self.user)

        self.request.session["oidc_authenticated"] = True
        expiration_interval = self.get_settings("OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS", 60 * 15)
        self.request.session["oidc_id_token_expiration"] = time.time() + expiration_interval
        return HttpResponseRedirect(self.success_url)

    def login_failure(self):
        context = {
            "site_header": admin.site.site_header,
            "site_title": admin.site.site_title,
            "oidc_only_login": getattr(settings, "OIDC_ONLY_LOGIN", False),
            "oidc_provider_name": getattr(settings, "OIDC_PROVIDER_NAME", "SSO"),
        }
        return render(self.request, "oidc/login_failed.html", context, status=403)


class TabbyOIDCLogoutView(OIDCLogoutView):
    @staticmethod
    def get_settings(attr, *args):
        return resolve_oidc_setting(attr, *args)

    @property
    def redirect_url(self):
        return _logout_landing_url()


@never_cache
def oidc_logged_out_view(request):
    context = {
        "site_header": admin.site.site_header,
        "site_title": admin.site.site_title,
        "oidc_only_login": getattr(settings, "OIDC_ONLY_LOGIN", False),
        "oidc_provider_name": getattr(settings, "OIDC_PROVIDER_NAME", "SSO"),
    }
    return render(request, "oidc/logged_out.html", context)


@never_cache
def oidc_admin_login_view(request):
    next_url = get_next_url(request, REDIRECT_FIELD_NAME) or reverse("admin:index")
    if request.method == "GET" and admin.site.has_permission(request):
        return HttpResponseRedirect(next_url)

    oidc_login_url = (
        f"{reverse('oidc_authentication_init')}?{urlencode({REDIRECT_FIELD_NAME: next_url})}"
    )

    if getattr(settings, "OIDC_ONLY_LOGIN", False):
        if request.user.is_authenticated:
            context = {
                "site_header": admin.site.site_header,
                "site_title": admin.site.site_title,
                "user_obj": request.user,
            }
            return render(request, "oidc/admin_forbidden.html", context, status=403)
        if request.method != "GET":
            return HttpResponseForbidden(
                "Password login is disabled when OIDC-only login is enabled."
            )
        return HttpResponseRedirect(oidc_login_url)

    context = {
        **admin.site.each_context(request),
        "title": "Log in",
        "subtitle": None,
        "app_path": request.get_full_path(),
        "username": request.user.get_username(),
        REDIRECT_FIELD_NAME: next_url,
        "oidc_enabled": True,
        "oidc_provider_name": getattr(settings, "OIDC_PROVIDER_NAME", "SSO"),
        "oidc_login_url": oidc_login_url,
    }
    request.current_app = admin.site.name
    return LoginView.as_view(
        extra_context=context,
        authentication_form=admin.site.login_form or AdminAuthenticationForm,
        template_name="oidc/admin_login.html",
    )(request)


@never_cache
def oidc_admin_logout_view(request):
    if (
        request.method == "POST"
        and request.user.is_authenticated
        and request.session.get("oidc_authenticated")
        and getattr(settings, "OIDC_PROVIDER_LOGOUT", False)
    ):
        return TabbyOIDCLogoutView.as_view()(request)
    return admin.site.logout(request)


@never_cache
def self_service_token_view(request):
    if not request.user.is_authenticated:
        init_url = reverse("oidc_authentication_init")
        return HttpResponseRedirect(
            f"{init_url}?{urlencode({REDIRECT_FIELD_NAME: request.get_full_path()})}"
        )

    if getattr(settings, "WEB_UI_ENABLED", False):
        return HttpResponseRedirect(reverse("portal_home"))

    token = request.session.pop("self_service_sync_token", None)
    user_configs = list(request.user.configs.order_by("-modified_at"))
    latest_config = user_configs[0] if user_configs else None
    config_names = [c.name for c in user_configs[:3]]
    last_version = request.user.active_version or (
        latest_config.last_used_with_version if latest_config else None
    )

    context = {
        "site_header": admin.site.site_header,
        "site_title": admin.site.site_title,
        "user_obj": request.user,
        "token": token,
        "has_token": bool(request.user.config_sync_token_hash),
        "server_url": request.build_absolute_uri("/").rstrip("/"),
        "is_staff": request.user.is_staff,
        "oidc_provider_name": getattr(settings, "OIDC_PROVIDER_NAME", "SSO"),
        "oidc_linked": bool(request.user.oidc_sub),
        "config_count": len(user_configs),
        "config_names": config_names,
        "last_synced_at": latest_config.modified_at if latest_config else None,
        "last_version": last_version,
    }
    return render(request, "oidc/token.html", context)


@never_cache
@require_POST
def self_service_regenerate_token_view(request):
    if not request.user.is_authenticated:
        init_url = reverse("oidc_authentication_init")
        token_url = reverse("oidc_self_service_token")
        return HttpResponseRedirect(f"{init_url}?{urlencode({REDIRECT_FIELD_NAME: token_url})}")

    token = request.user.set_new_token()
    request.user.save()
    request.session["self_service_sync_token"] = token
    return HttpResponseRedirect(reverse("oidc_self_service_token"))
