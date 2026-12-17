import re
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import Config, User

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_USERNAME_VALIDATOR = UnicodeUsernameValidator()


def format_size(content: str) -> str:
    size = len((content or "").encode("utf-8"))
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def safe_download_filename(name: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("-", (name or "config").strip()).strip("-.")
    if not cleaned:
        cleaned = "config"
    if not cleaned.lower().endswith((".yaml", ".yml")):
        cleaned = f"{cleaned}.yaml"
    return cleaned[:100]


def _login_redirect_url(request, next_url: str) -> str:
    if getattr(settings, "OIDC_ENABLED", False) and getattr(settings, "OIDC_ONLY_LOGIN", False):
        base = reverse("oidc_authentication_init")
    else:
        base = reverse("admin:login")
    return f"{base}?{urlencode({REDIRECT_FIELD_NAME: next_url})}"


def _logout_action_url() -> str:
    if getattr(settings, "OIDC_ENABLED", False):
        return reverse("oidc_logout")
    return reverse("admin:logout")


def _safe_next_url(request, candidate: str | None, fallback: str) -> str:
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def _portal_context(request, *, active_tab: str, title: str, **extra) -> dict:
    return {
        "title": title,
        "active_tab": active_tab,
        "user_obj": request.user,
        "is_staff": request.user.is_authenticated and request.user.is_staff,
        "oidc_enabled": getattr(settings, "OIDC_ENABLED", False),
        "oidc_provider_name": getattr(settings, "OIDC_PROVIDER_NAME", "SSO"),
        "logout_url": _logout_action_url(),
        "server_url": request.build_absolute_uri("/").rstrip("/"),
        **extra,
    }


def portal_login_required(view_func):
    @wraps(view_func)
    @never_cache
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated or not request.user.is_active:
            next_target = (
                request.get_full_path() if request.method == "GET" else reverse("portal_home")
            )
            return HttpResponseRedirect(_login_redirect_url(request, next_target))
        return view_func(request, *args, **kwargs)

    return wrapper


def portal_staff_required(view_func):
    @wraps(view_func)
    @portal_login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            context = _portal_context(request, active_tab="", title="Admin access required")
            return render(request, "portal/forbidden.html", context, status=403)
        return view_func(request, *args, **kwargs)

    return wrapper


def _get_accessible_config(request, pk: int, *, own_only: bool = False) -> Config:
    qs = Config.objects.select_related("user")
    if own_only or not request.user.is_staff:
        qs = qs.filter(user=request.user)
    return get_object_or_404(qs, pk=pk)


@never_cache
def portal_root_redirect(request):
    return HttpResponseRedirect(reverse("portal_home"))


@portal_login_required
def portal_home(request):
    token = request.session.pop("portal_sync_token", None) or request.session.pop(
        "self_service_sync_token", None
    )
    configs = list(request.user.configs.order_by("-modified_at"))
    active_id = request.user.active_config_id
    config_rows = [
        {
            "obj": cfg,
            "is_active": cfg.pk == active_id,
            "size": format_size(cfg.content),
        }
        for cfg in configs
    ]

    context = _portal_context(
        request,
        active_tab="my_sync",
        title="My Sync",
        token=token,
        has_token=bool(request.user.config_sync_token_hash),
        oidc_linked=bool(request.user.oidc_sub),
        config_rows=config_rows,
        config_count=len(config_rows),
    )
    return render(request, "portal/home.html", context)


@require_POST
@portal_login_required
def portal_regenerate_token(request):
    token = request.user.set_new_token()
    request.user.save()
    request.session["portal_sync_token"] = token
    return HttpResponseRedirect(reverse("portal_home"))


@portal_login_required
def portal_config_detail(request, pk: int):
    cfg = _get_accessible_config(request, pk)
    is_owner = cfg.user_id == request.user.pk
    is_active = cfg.user.active_config_id == cfg.pk
    from_admin = request.GET.get("from") == "admin" and request.user.is_staff
    back_url = reverse("portal_admin_configs") if from_admin else reverse("portal_home")
    back_label = "Back to All Configs" if from_admin else "Back to My Sync"
    active_tab = "admin_configs" if from_admin else "my_sync"
    line_count = len(cfg.content.splitlines()) if cfg.content else 0

    context = _portal_context(
        request,
        active_tab=active_tab,
        title=cfg.name,
        config=cfg,
        is_owner=is_owner,
        is_active=is_active,
        size=format_size(cfg.content),
        line_count=line_count,
        back_url=back_url,
        back_label=back_label,
    )
    return render(request, "portal/config_detail.html", context)


@portal_login_required
def portal_config_download(request, pk: int):
    cfg = _get_accessible_config(request, pk)
    filename = safe_download_filename(cfg.name)
    response = HttpResponse(cfg.content, content_type="application/yaml; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_POST
@portal_login_required
def portal_config_set_active(request, pk: int):
    cfg = _get_accessible_config(request, pk, own_only=True)
    request.user.active_config = cfg
    request.user.save()
    messages.success(request, f'"{cfg.name}" is now your active config.')
    target = _safe_next_url(request, request.POST.get("next"), reverse("portal_home"))
    return HttpResponseRedirect(target)


@require_POST
@portal_login_required
def portal_config_delete(request, pk: int):
    cfg = _get_accessible_config(request, pk)
    name = cfg.name
    cfg.delete()
    messages.success(request, f'Deleted config "{name}".')
    target = _safe_next_url(request, request.POST.get("next"), reverse("portal_home"))
    return HttpResponseRedirect(target)


@portal_staff_required
def portal_admin_users(request):
    query = request.GET.get("q", "").strip()
    active_filter = request.GET.get("filter", "all").strip().lower()
    if active_filter not in ("all", "oidc", "local", "staff", "inactive"):
        active_filter = "all"

    base_qs = User.objects.annotate(config_count=Count("configs")).order_by("username")
    counts = {
        "all": base_qs.count(),
        "oidc": base_qs.filter(oidc_sub__isnull=False).count(),
        "local": base_qs.filter(oidc_sub__isnull=True).count(),
        "staff": base_qs.filter(is_staff=True).count(),
        "inactive": base_qs.filter(is_active=False).count(),
    }

    qs = base_qs
    if query:
        qs = qs.filter(Q(username__icontains=query) | Q(email__icontains=query))
    if active_filter == "oidc":
        qs = qs.filter(oidc_sub__isnull=False)
    elif active_filter == "local":
        qs = qs.filter(oidc_sub__isnull=True)
    elif active_filter == "staff":
        qs = qs.filter(is_staff=True)
    elif active_filter == "inactive":
        qs = qs.filter(is_active=False)

    issued_token = request.session.pop("portal_admin_token_info", None)
    context = _portal_context(
        request,
        active_tab="admin_users",
        title="Users",
        users=list(qs),
        query=query,
        active_filter=active_filter,
        counts=counts,
        issued_token=issued_token,
    )
    return render(request, "portal/admin_users.html", context)


@require_POST
@portal_staff_required
def portal_admin_user_create(request):
    username = request.POST.get("username", "").strip()
    email = request.POST.get("email", "").strip()
    is_staff = request.POST.get("is_staff") in ("1", "true", "on")

    if not username:
        messages.error(request, "Username is required.")
        return HttpResponseRedirect(reverse("portal_admin_users"))

    try:
        _USERNAME_VALIDATOR(username)
    except ValidationError:
        messages.error(
            request,
            "Username may only contain letters, digits, and @/./+/-/_ characters.",
        )
        return HttpResponseRedirect(reverse("portal_admin_users"))

    if User.objects.filter(username=username).exists():
        messages.error(request, f'A user named "{username}" already exists.')
        return HttpResponseRedirect(reverse("portal_admin_users"))

    new_user = User.objects.create_user(
        username=username,
        email=email,
        password=None,
        is_staff=is_staff,
    )
    request.session["portal_admin_token_info"] = {
        "username": new_user.username,
        "token": new_user._just_generated_token,
        "action": "created",
    }
    return HttpResponseRedirect(reverse("portal_admin_users"))


@require_POST
@portal_staff_required
def portal_admin_user_rotate_token(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    token = target.set_new_token()
    target.save()
    request.session["portal_admin_token_info"] = {
        "username": target.username,
        "token": token,
        "action": "rotated",
    }
    return HttpResponseRedirect(reverse("portal_admin_users"))


@require_POST
@portal_staff_required
def portal_admin_user_toggle_active(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "You cannot disable your own account.")
        return HttpResponseRedirect(reverse("portal_admin_users"))

    target.is_active = not target.is_active
    target.save()
    state = "enabled" if target.is_active else "disabled"
    messages.success(request, f'User "{target.username}" {state}.')
    return HttpResponseRedirect(reverse("portal_admin_users"))


@require_POST
@portal_staff_required
def portal_admin_user_unlink_oidc(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    if target.oidc_sub:
        target.oidc_issuer = None
        target.oidc_sub = None
        target.save()
        messages.success(request, f'Cleared OIDC link for "{target.username}".')
    else:
        raise Http404("User has no OIDC link.")
    return HttpResponseRedirect(reverse("portal_admin_users"))


@portal_staff_required
def portal_admin_configs(request):
    query = request.GET.get("q", "").strip()
    owner_raw = request.GET.get("user", "").strip()
    selected_owner = int(owner_raw) if owner_raw.isdigit() else None

    qs = Config.objects.select_related("user").order_by("-modified_at")
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(user__username__icontains=query))
    if selected_owner is not None:
        qs = qs.filter(user_id=selected_owner)

    config_rows = [
        {
            "obj": cfg,
            "is_active": cfg.user.active_config_id == cfg.pk,
            "size": format_size(cfg.content),
        }
        for cfg in qs
    ]
    owners = list(User.objects.order_by("username").only("id", "username"))

    context = _portal_context(
        request,
        active_tab="admin_configs",
        title="All Configs",
        config_rows=config_rows,
        total_count=len(config_rows),
        query=query,
        owners=owners,
        selected_owner=selected_owner,
    )
    return render(request, "portal/admin_configs.html", context)
