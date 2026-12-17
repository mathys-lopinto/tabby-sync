import difflib
import re
import sys
import time
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode

import django
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connection
from django.db.models import Count, Max, Q
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import Config, User

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_USERNAME_VALIDATOR = UnicodeUsernameValidator()
_SUPERUSER_MANAGE_MSG = "Only a superuser can manage a superuser account."
_NAME_MAX_LENGTH = 150
_APP_VERSION_CACHE: str | None = None
_YAML_KV_RE = re.compile(r"^(\s*(?:-\s+)?)([A-Za-z0-9_.-]+)(\s*:\s*)(.*)$")
_YAML_SCALAR_NUM_BOOL_RE = re.compile(
    r"^(?:true|false|null|~|-?\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)


def format_size(content: str) -> str:
    return format_bytes(len((content or "").encode("utf-8")))


def format_bytes(size: int) -> str:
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


def _tint_yaml_value(raw_val: str) -> str:
    if not raw_val:
        return ""
    # Split off an unquoted inline comment (preceded by whitespace).
    comment_html = ""
    val = raw_val
    if " #" in val and not (val.startswith(("'", '"')) and val.endswith(("'", '"'))):
        val, comment = val.split(" #", 1)
        comment_html = f' <span class="tok-c">#{escape(comment)}</span>'

    stripped = val.strip()
    if not stripped:
        return f"{escape(val)}{comment_html}"

    lead_len = len(val) - len(val.lstrip())
    lead = escape(val[:lead_len])
    tail_len = len(val) - len(val.rstrip())
    tail = escape(val[len(val) - tail_len :]) if tail_len else ""

    if _YAML_SCALAR_NUM_BOOL_RE.match(stripped):
        cls = "tok-n"
    elif stripped in ("[]", "{}") or stripped.startswith(("[", "{")):
        cls = "tok-p"
    else:
        cls = "tok-s"
    return f'{lead}<span class="{cls}">{escape(stripped)}</span>{tail}{comment_html}'


def highlight_yaml(content: str) -> str:
    """Escape and softly tint YAML/config text without external dependencies."""
    if not content:
        return ""
    out_lines: list[str] = []
    for line in content.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            indent = escape(line[: len(line) - len(stripped)])
            out_lines.append(f'{indent}<span class="tok-c">{escape(stripped)}</span>')
            continue

        match = _YAML_KV_RE.match(line)
        if match:
            prefix, key, sep, val = match.groups()
            tinted_val = _tint_yaml_value(val)
            out_lines.append(
                f'{escape(prefix)}<span class="tok-k">{escape(key)}</span>'
                f'<span class="tok-p">{escape(sep)}</span>{tinted_val}'
            )
            continue

        if stripped.startswith("- "):
            indent = escape(line[: len(line) - len(stripped)])
            item_val = _tint_yaml_value(stripped[2:])
            out_lines.append(f'{indent}<span class="tok-p">- </span>{item_val}')
            continue

        out_lines.append(escape(line))
    return mark_safe("\n".join(out_lines))


def build_config_diff(left: Config, right: Config) -> tuple[list[dict], int, int]:
    left_lines = (left.content or "").splitlines()
    right_lines = (right.content or "").splitlines()
    raw = list(
        difflib.unified_diff(
            left_lines,
            right_lines,
            fromfile=left.name,
            tofile=right.name,
            lineterm="",
            n=3,
        )
    )
    rows: list[dict] = []
    added = 0
    removed = 0
    for line in raw:
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            rows.append({"kind": "hunk", "text": line})
        elif line.startswith("+"):
            added += 1
            rows.append({"kind": "add", "text": line})
        elif line.startswith("-"):
            removed += 1
            rows.append({"kind": "del", "text": line})
        else:
            rows.append({"kind": "ctx", "text": line})
    return rows, added, removed


def _db_engine_label() -> str:
    engine = settings.DATABASES.get("default", {}).get("ENGINE", "")
    if "postgresql" in engine or "postgres" in engine:
        return "PostgreSQL"
    if "mysql" in engine:
        return "MySQL / MariaDB"
    if "sqlite" in engine:
        return "SQLite"
    return engine or "Unknown"


def _login_redirect_url(request, next_url: str) -> str:
    if getattr(settings, "OIDC_ENABLED", False) and getattr(settings, "OIDC_ONLY_LOGIN", False):
        base = reverse("oidc_authentication_init")
    else:
        base = reverse("portal_login")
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
        "is_superuser": request.user.is_authenticated and request.user.is_superuser,
        "show_django_admin": bool(getattr(settings, "WEB_UI_SHOW_DJANGO_ADMIN", False)),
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


@never_cache
def portal_login(request):
    from django.contrib.auth.forms import AuthenticationForm
    from django.contrib.auth.views import LoginView

    next_url = _safe_next_url(request, request.GET.get(REDIRECT_FIELD_NAME), reverse("portal_home"))
    if request.method == "GET" and request.user.is_authenticated and request.user.is_active:
        return HttpResponseRedirect(next_url)

    oidc_enabled = getattr(settings, "OIDC_ENABLED", False)
    if oidc_enabled and getattr(settings, "OIDC_ONLY_LOGIN", False):
        init_url = reverse("oidc_authentication_init")
        return HttpResponseRedirect(f"{init_url}?{urlencode({REDIRECT_FIELD_NAME: next_url})}")

    oidc_login_url = (
        f"{reverse('oidc_authentication_init')}?{urlencode({REDIRECT_FIELD_NAME: next_url})}"
        if oidc_enabled
        else ""
    )
    extra = _portal_context(
        request,
        active_tab="",
        title="Sign in",
        oidc_login_url=oidc_login_url,
        next=next_url,
    )
    return LoginView.as_view(
        template_name="portal/login.html",
        authentication_form=AuthenticationForm,
        extra_context=extra,
    )(request)


@portal_login_required
def portal_home(request):
    token = request.session.pop("portal_sync_token", None) or request.session.pop(
        "self_service_sync_token", None
    )
    configs = list(request.user.configs.order_by("-modified_at"))
    latest_cfg = configs[0] if configs else None
    active_id = request.user.active_config_id
    # Pin the active config to the top for quick scanning.
    configs.sort(key=lambda c: c.pk != active_id)
    config_rows = [
        {
            "obj": cfg,
            "is_active": cfg.pk == active_id,
            "size": format_size(cfg.content),
        }
        for cfg in configs
    ]
    by_id = {cfg.pk: cfg for cfg in configs}
    active_cfg = by_id.get(active_id) if active_id else None
    total_config_bytes = sum(len((cfg.content or "").encode("utf-8")) for cfg in configs)

    selected_raw = request.GET.get("config", "").strip()
    selected_cfg = by_id.get(int(selected_raw)) if selected_raw.isdigit() else None

    can_compare = len(configs) >= 2
    pane_tab = request.GET.get("tab", "view").strip().lower()
    if pane_tab not in ("view", "edit", "diff"):
        pane_tab = "view"
    if pane_tab == "diff" and not can_compare:
        pane_tab = "view"

    compare_cfg = None
    compare_choices: list[Config] = []
    diff_rows: list[dict] = []
    diff_added = 0
    diff_removed = 0
    if selected_cfg and can_compare:
        compare_choices = [c for c in configs if c.pk != selected_cfg.pk]
        compare_raw = request.GET.get("compare", "").strip()
        if compare_raw.isdigit():
            candidate = by_id.get(int(compare_raw))
            if candidate and candidate.pk != selected_cfg.pk:
                compare_cfg = candidate
        if compare_cfg is None and compare_choices:
            compare_cfg = compare_choices[0]
        if pane_tab == "diff" and compare_cfg is not None:
            diff_rows, diff_added, diff_removed = build_config_diff(selected_cfg, compare_cfg)

    selected_line_count = (
        len(selected_cfg.content.splitlines()) if selected_cfg and selected_cfg.content else 0
    )

    context = _portal_context(
        request,
        active_tab="my_sync",
        title="My Sync",
        token=token,
        has_token=bool(request.user.config_sync_token_hash),
        oidc_linked=bool(request.user.oidc_sub),
        config_rows=config_rows,
        config_count=len(config_rows),
        total_config_size=format_bytes(total_config_bytes),
        active_cfg=active_cfg,
        active_cfg_size=format_size(active_cfg.content) if active_cfg else None,
        latest_cfg=latest_cfg,
        first_cfg=active_cfg or (configs[0] if configs else None),
        can_compare=can_compare,
        selected_cfg=selected_cfg,
        selected_is_active=bool(selected_cfg and selected_cfg.pk == active_id),
        selected_size=format_size(selected_cfg.content) if selected_cfg else "0 B",
        selected_line_count=selected_line_count,
        selected_highlighted_yaml=highlight_yaml(selected_cfg.content) if selected_cfg else "",
        user_active_version=request.user.active_version or "",
        pane_tab=pane_tab,
        compare_cfg=compare_cfg,
        compare_choices=compare_choices,
        diff_rows=diff_rows,
        diff_added=diff_added,
        diff_removed=diff_removed,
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
    from_admin = (request.GET.get("from") == "admin" or not is_owner) and request.user.is_staff
    back_url = reverse("portal_admin_configs") if from_admin else reverse("portal_home")
    back_label = "Configs" if from_admin else "My Sync"
    active_tab = "admin_configs" if from_admin else "my_sync"
    edit_mode = request.GET.get("mode") == "edit"
    line_count = len(cfg.content.splitlines()) if cfg.content else 0
    peer_count = Config.objects.count() if request.user.is_staff else request.user.configs.count()

    context = _portal_context(
        request,
        active_tab=active_tab,
        title=cfg.name,
        config=cfg,
        highlighted_yaml=highlight_yaml(cfg.content),
        is_owner=is_owner,
        is_active=is_active,
        from_admin=from_admin,
        edit_mode=edit_mode,
        size=format_size(cfg.content),
        line_count=line_count,
        back_url=back_url,
        back_label=back_label,
        can_compare=peer_count >= 2,
    )
    return render(request, "portal/config_detail.html", context)


@require_POST
@portal_login_required
def portal_config_edit(request, pk: int):
    cfg = _get_accessible_config(request, pk)
    from_admin = request.POST.get("from") == "admin" and request.user.is_staff
    fallback = reverse("portal_config_detail", args=[cfg.pk])
    if from_admin:
        fallback = f"{fallback}?from=admin"
    target = _safe_next_url(request, request.POST.get("next"), fallback)

    content = request.POST.get("content")
    if content is None:
        messages.error(request, "Config content is required.")
        return HttpResponseRedirect(target)

    # Normalize CRLF from browser textareas to LF so synced configs stay clean.
    cfg.content = content.replace("\r\n", "\n")
    cfg.save()
    messages.success(request, f'Saved changes to "{cfg.name}".')
    return HttpResponseRedirect(target)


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
def portal_config_rename(request, pk: int):
    cfg = _get_accessible_config(request, pk)
    new_name = request.POST.get("name", "").strip()
    fallback = reverse("portal_config_detail", args=[cfg.pk])
    target = _safe_next_url(request, request.POST.get("next"), fallback)

    if not new_name:
        messages.error(request, "Config name cannot be empty.")
        return HttpResponseRedirect(target)
    if len(new_name) > 255:
        messages.error(request, "Config name must be 255 characters or fewer.")
        return HttpResponseRedirect(target)

    old_name = cfg.name
    cfg.name = new_name
    cfg.save()
    messages.success(request, f'Renamed config "{old_name}" to "{new_name}".')
    return HttpResponseRedirect(target)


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


@portal_login_required
def portal_config_diff(request):
    from_admin = request.GET.get("from") == "admin" and request.user.is_staff
    left_raw = request.GET.get("left", "").strip()
    right_raw = request.GET.get("right", "").strip()
    origin_raw = request.GET.get("origin", "").strip()

    if request.user.is_staff and from_admin:
        available = list(Config.objects.select_related("user").order_by("user__username", "name"))
    else:
        available = list(request.user.configs.select_related("user").order_by("-modified_at"))
        requested_ids = {int(v) for v in (left_raw, right_raw, origin_raw) if v.isdigit()}
        own_ids = {c.pk for c in available}
        if request.user.is_staff and (len(available) < 2 or not requested_ids.issubset(own_ids)):
            available = list(
                Config.objects.select_related("user").order_by("user__username", "name")
            )

    by_id = {c.pk: c for c in available}

    left_cfg = by_id.get(int(left_raw)) if left_raw.isdigit() else None
    right_cfg = by_id.get(int(right_raw)) if right_raw.isdigit() else None

    if left_cfg is None and available:
        left_cfg = available[0]
    if right_cfg is None and len(available) >= 2:
        right_cfg = next((c for c in available if c.pk != left_cfg.pk), available[0])

    origin_cfg = by_id.get(int(origin_raw)) if origin_raw.isdigit() else None

    diff_rows: list[dict] = []
    added = 0
    removed = 0
    if left_cfg and right_cfg:
        diff_rows, added, removed = build_config_diff(left_cfg, right_cfg)

    section_url = reverse("portal_admin_configs") if from_admin else reverse("portal_home")
    section_label = "Configs" if from_admin else "My Sync"
    origin_url = None
    if origin_cfg:
        origin_url = reverse("portal_config_detail", args=[origin_cfg.pk])
        if from_admin:
            origin_url = f"{origin_url}?from=admin"
    back_url = origin_url or section_url
    back_label = f"Back to {origin_cfg.name}" if origin_cfg else f"Back to {section_label}"
    active_tab = "admin_configs" if from_admin else "my_sync"

    context = _portal_context(
        request,
        active_tab=active_tab,
        title="Compare Configs",
        available=available,
        left_cfg=left_cfg,
        right_cfg=right_cfg,
        origin_cfg=origin_cfg,
        origin_url=origin_url,
        section_url=section_url,
        section_label=section_label,
        diff_rows=diff_rows,
        added=added,
        removed=removed,
        same_config=bool(left_cfg and right_cfg and left_cfg.pk == right_cfg.pk),
        from_admin=from_admin,
        back_url=back_url,
        back_label=back_label,
    )
    return render(request, "portal/config_diff.html", context)


@portal_staff_required
def portal_admin_users(request):
    query = request.GET.get("q", "").strip()
    active_filter = request.GET.get("filter", "all").strip().lower()
    if active_filter not in ("all", "oidc", "local", "staff", "inactive"):
        active_filter = "all"

    base_qs = (
        User.objects.select_related("active_config")
        .annotate(config_count=Count("configs"))
        .order_by("username")
    )
    counts = {
        "all": base_qs.count(),
        "oidc": base_qs.filter(oidc_sub__isnull=False).count(),
        "local": base_qs.filter(oidc_sub__isnull=True).count(),
        "staff": base_qs.filter(is_staff=True).count(),
        "inactive": base_qs.filter(is_active=False).count(),
    }

    qs = base_qs
    if query:
        qs = qs.filter(
            Q(username__icontains=query)
            | Q(email__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
        )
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
    first_name = _clipped_name(request.POST.get("first_name", ""))
    last_name = _clipped_name(request.POST.get("last_name", ""))
    is_staff = _checked(request, "is_staff")
    is_superuser = _checked(request, "is_superuser") and request.user.is_superuser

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
        first_name=first_name,
        last_name=last_name,
        is_staff=is_staff or is_superuser,
        is_superuser=is_superuser,
    )
    request.session["portal_admin_token_info"] = {
        "username": new_user.username,
        "token": new_user._just_generated_token,
        "action": "created",
    }
    return HttpResponseRedirect(reverse("portal_admin_users"))


def _deny_superuser_target(request, target):
    """Staff may not change a superuser. Returns a redirect when blocked."""
    if target.is_superuser and not request.user.is_superuser:
        messages.error(request, _SUPERUSER_MANAGE_MSG)
        return HttpResponseRedirect(reverse("portal_admin_users"))
    return None


def _can_manage_user(request, target: User) -> bool:
    return request.user.is_superuser or not target.is_superuser


def _parse_id_set(raw_values) -> set[int]:
    ids: set[int] = set()
    for value in raw_values or []:
        try:
            ids.add(int(value))
        except TypeError, ValueError:
            continue
    return ids


def _user_detail_redirect(pk: int) -> HttpResponseRedirect:
    return HttpResponseRedirect(reverse("portal_admin_user_detail", args=[pk]))


def _checked(request, name: str) -> bool:
    return request.POST.get(name) in ("1", "true", "on")


def _clipped_name(raw: str) -> str:
    return (raw or "").strip()[:_NAME_MAX_LENGTH]


def _apply_profile_fields(request, target: User) -> str | None:
    """Update names/email/password from POST. Returns an error message or None."""
    email = request.POST.get("email", "").strip()
    if email:
        try:
            validate_email(email)
        except ValidationError:
            return "Enter a valid email address."

    password = request.POST.get("password", "")
    password_confirm = request.POST.get("password_confirm", "")
    new_password = None
    if password or password_confirm:
        if password != password_confirm:
            return "Passwords do not match."
        try:
            validate_password(password, user=target)
        except ValidationError as exc:
            return " ".join(exc.messages)
        new_password = password

    target.email = email
    target.first_name = _clipped_name(request.POST.get("first_name", ""))
    target.last_name = _clipped_name(request.POST.get("last_name", ""))
    if new_password is not None:
        target.set_password(new_password)
    return None


def _app_version() -> str:
    """Read version from backend/pyproject.toml (package-mode=false in Docker)."""
    global _APP_VERSION_CACHE
    if _APP_VERSION_CACHE is not None:
        return _APP_VERSION_CACHE

    version = "dev"
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        for line in pyproject.read_text(encoding="utf-8").splitlines():
            if line.startswith("version"):
                _, _, rhs = line.partition("=")
                version = rhs.strip().strip("\"'") or version
                break
    except OSError:
        pass
    _APP_VERSION_CACHE = version
    return version


@require_POST
@portal_staff_required
def portal_admin_user_rotate_token(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    denied = _deny_superuser_target(request, target)
    if denied:
        return denied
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
    denied = _deny_superuser_target(request, target)
    if denied:
        return denied

    target.is_active = not target.is_active
    target.save()
    state = "enabled" if target.is_active else "disabled"
    messages.success(request, f'User "{target.username}" {state}.')
    return HttpResponseRedirect(reverse("portal_admin_users"))


@require_POST
@portal_staff_required
def portal_admin_user_unlink_oidc(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    denied = _deny_superuser_target(request, target)
    if denied:
        return denied
    if target.oidc_sub:
        target.oidc_issuer = None
        target.oidc_sub = None
        target.save()
        messages.success(request, f'Cleared OIDC link for "{target.username}".')
    else:
        raise Http404("User has no OIDC link.")
    return HttpResponseRedirect(reverse("portal_admin_users"))


@portal_staff_required
@require_GET
def portal_admin_user_detail(request, pk: int):
    target = get_object_or_404(
        User.objects.select_related("active_config").prefetch_related("groups", "user_permissions"),
        pk=pk,
    )
    can_manage = _can_manage_user(request, target)
    is_self = target.pk == request.user.pk
    user_configs = list(target.configs.order_by("name"))
    context = _portal_context(
        request,
        active_tab="admin_users",
        title=f"User · {target.username}",
        target=target,
        can_manage=can_manage,
        is_self=is_self,
        user_configs=user_configs,
        all_groups=list(Group.objects.order_by("name")),
        all_permissions=list(
            Permission.objects.select_related("content_type").order_by(
                "content_type__app_label", "codename"
            )
        ),
        selected_group_ids={g.pk for g in target.groups.all()},
        selected_permission_ids={p.pk for p in target.user_permissions.all()},
        has_local_password=bool(target.password and target.has_usable_password()),
    )
    return render(request, "portal/admin_user_detail.html", context)


@require_POST
@portal_staff_required
def portal_admin_user_edit(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    denied = _deny_superuser_target(request, target)
    if denied:
        return denied

    error = _apply_profile_fields(request, target)
    if error:
        messages.error(request, error)
        return _user_detail_redirect(pk)

    username = request.POST.get("username", target.username).strip()
    if username != target.username:
        try:
            _USERNAME_VALIDATOR(username)
        except ValidationError:
            messages.error(
                request,
                "Username may only contain letters, digits, and @/./+/-/_ characters.",
            )
            return _user_detail_redirect(pk)
        if User.objects.filter(username=username).exclude(pk=target.pk).exists():
            messages.error(request, f'A user named "{username}" already exists.')
            return _user_detail_redirect(pk)
        target.username = username

    is_self = target.pk == request.user.pk
    if not is_self:
        new_staff = _checked(request, "is_staff")
        new_active = _checked(request, "is_active")
        target.is_active = new_active
        if request.user.is_superuser:
            new_super = _checked(request, "is_superuser")
            target.is_superuser = new_super
            target.is_staff = new_staff or new_super
        else:
            target.is_staff = new_staff

    if "active_config" in request.POST:
        active_config_raw = request.POST.get("active_config", "").strip()
        if active_config_raw == "":
            target.active_config = None
        elif active_config_raw.isdigit():
            cfg = target.configs.filter(pk=int(active_config_raw)).first()
            if cfg is None:
                messages.error(request, "Active config must belong to this user.")
                return _user_detail_redirect(pk)
            target.active_config = cfg

    if "active_version" in request.POST:
        target.active_version = (request.POST.get("active_version", "") or "").strip()[:32] or None

    if "oidc_issuer" in request.POST or "oidc_sub" in request.POST:
        oidc_issuer = (request.POST.get("oidc_issuer", "") or "").strip()[:255] or None
        oidc_sub = (request.POST.get("oidc_sub", "") or "").strip()[:255] or None
        if bool(oidc_issuer) != bool(oidc_sub):
            messages.error(request, "OIDC issuer and subject must both be set, or both cleared.")
            return _user_detail_redirect(pk)
        target.oidc_issuer = oidc_issuer
        target.oidc_sub = oidc_sub

    target.save()

    if "groups" in request.POST:
        target.groups.set(
            Group.objects.filter(pk__in=_parse_id_set(request.POST.getlist("groups")))
        )
    if "user_permissions" in request.POST:
        target.user_permissions.set(
            Permission.objects.filter(
                pk__in=_parse_id_set(request.POST.getlist("user_permissions"))
            )
        )

    messages.success(request, f'Updated user "{target.username}".')
    return _user_detail_redirect(pk)


@portal_login_required
def portal_profile(request):
    """Any authenticated user can view/update their own name, email, and password."""
    target = request.user
    if request.method == "POST":
        error = _apply_profile_fields(request, target)
        if error:
            messages.error(request, error)
            return HttpResponseRedirect(reverse("portal_profile"))
        target.save()
        messages.success(request, "Profile updated.")
        return HttpResponseRedirect(reverse("portal_profile"))

    auth_label = "OIDC"
    if not target.oidc_sub:
        auth_label = (
            "Local Password" if target.password and target.has_usable_password() else "Local Unset"
        )
    context = _portal_context(
        request,
        active_tab="profile",
        title="Profile",
        profile_user=target,
        auth_label=auth_label,
        has_local_password=bool(target.password and target.has_usable_password()),
    )
    return render(request, "portal/profile.html", context)


@require_POST
@portal_staff_required
def portal_admin_user_delete(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "You cannot delete your own account.")
        return HttpResponseRedirect(reverse("portal_admin_users"))
    denied = _deny_superuser_target(request, target)
    if denied:
        return denied

    username = target.username
    target.delete()
    messages.success(request, f'Deleted user "{username}".')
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
        title="Configs",
        config_rows=config_rows,
        total_count=len(config_rows),
        can_compare=Config.objects.count() >= 2,
        query=query,
        owners=owners,
        selected_owner=selected_owner,
    )
    return render(request, "portal/admin_configs.html", context)


@require_POST
@portal_staff_required
def portal_admin_config_create(request):
    name = (request.POST.get("name", "") or "").strip()[:255]
    content = request.POST.get("content", "")
    owner_raw = request.POST.get("user", "").strip()
    owner = get_object_or_404(User, pk=int(owner_raw)) if owner_raw.isdigit() else None
    if owner is None:
        messages.error(request, "Choose an owner for the new config.")
        return HttpResponseRedirect(reverse("portal_admin_configs"))
    if not _can_manage_user(request, owner):
        messages.error(request, _SUPERUSER_MANAGE_MSG)
        return HttpResponseRedirect(reverse("portal_admin_configs"))
    if content is None or content == "":
        messages.error(request, "Config content is required.")
        return HttpResponseRedirect(reverse("portal_admin_configs"))

    cfg = Config.objects.create(user=owner, name=name or "", content=content.replace("\r\n", "\n"))
    messages.success(request, f'Created config "{cfg.name}" for {owner.username}.')
    return HttpResponseRedirect(f"{reverse('portal_config_detail', args=[cfg.pk])}?from=admin")


@portal_staff_required
def portal_admin_groups(request):
    groups = list(Group.objects.annotate(user_count=Count("user")).order_by("name"))
    context = _portal_context(
        request,
        active_tab="admin_groups",
        title="Groups",
        groups=groups,
    )
    return render(request, "portal/admin_groups.html", context)


@require_POST
@portal_staff_required
def portal_admin_group_create(request):
    name = (request.POST.get("name", "") or "").strip()[:150]
    if not name:
        messages.error(request, "Group name is required.")
        return HttpResponseRedirect(reverse("portal_admin_groups"))
    if Group.objects.filter(name=name).exists():
        messages.error(request, f'A group named "{name}" already exists.')
        return HttpResponseRedirect(reverse("portal_admin_groups"))
    group = Group.objects.create(name=name)
    permission_ids = _parse_id_set(request.POST.getlist("permissions"))
    if permission_ids:
        group.permissions.set(Permission.objects.filter(pk__in=permission_ids))
    messages.success(request, f'Created group "{group.name}".')
    return HttpResponseRedirect(reverse("portal_admin_group_detail", args=[group.pk]))


@portal_staff_required
@require_GET
def portal_admin_group_detail(request, pk: int):
    group = get_object_or_404(Group.objects.prefetch_related("permissions"), pk=pk)
    context = _portal_context(
        request,
        active_tab="admin_groups",
        title=f"Group · {group.name}",
        group=group,
        all_permissions=list(
            Permission.objects.select_related("content_type").order_by(
                "content_type__app_label", "codename"
            )
        ),
        selected_permission_ids={p.pk for p in group.permissions.all()},
        member_count=group.user_set.count(),
    )
    return render(request, "portal/admin_group_detail.html", context)


@require_POST
@portal_staff_required
def portal_admin_group_edit(request, pk: int):
    group = get_object_or_404(Group, pk=pk)
    name = (request.POST.get("name", "") or "").strip()[:150]
    if not name:
        messages.error(request, "Group name is required.")
        return HttpResponseRedirect(reverse("portal_admin_group_detail", args=[pk]))
    if Group.objects.filter(name=name).exclude(pk=group.pk).exists():
        messages.error(request, f'A group named "{name}" already exists.')
        return HttpResponseRedirect(reverse("portal_admin_group_detail", args=[pk]))
    group.name = name
    group.save()
    if "permissions" in request.POST:
        group.permissions.set(
            Permission.objects.filter(pk__in=_parse_id_set(request.POST.getlist("permissions")))
        )
    messages.success(request, f'Updated group "{group.name}".')
    return HttpResponseRedirect(reverse("portal_admin_group_detail", args=[pk]))


@require_POST
@portal_staff_required
def portal_admin_group_delete(request, pk: int):
    group = get_object_or_404(Group, pk=pk)
    name = group.name
    group.delete()
    messages.success(request, f'Deleted group "{name}".')
    return HttpResponseRedirect(reverse("portal_admin_groups"))


@portal_staff_required
def portal_admin_status(request):
    t0 = time.monotonic()
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    db_latency_ms = round((time.monotonic() - t0) * 1000, 1)

    total_users = User.objects.count()
    active_users = User.objects.filter(is_active=True).count()
    staff_users = User.objects.filter(is_staff=True).count()
    oidc_linked_users = User.objects.filter(oidc_sub__isnull=False).count()

    total_configs = Config.objects.count()
    total_config_bytes = sum(
        len((content or "").encode("utf-8"))
        for content in Config.objects.values_list("content", flat=True)
    )
    last_sync_at = Config.objects.aggregate(latest=Max("modified_at"))["latest"]

    oidc_enabled = getattr(settings, "OIDC_ENABLED", False)
    oidc_only = getattr(settings, "OIDC_ONLY_LOGIN", False)
    if oidc_enabled and oidc_only:
        auth_mode = "OIDC only"
    elif oidc_enabled:
        auth_mode = "OIDC + Local"
    else:
        auth_mode = "Local only"

    staff_groups = getattr(settings, "OIDC_STAFF_GROUPS", [])
    super_groups = getattr(settings, "OIDC_SUPERUSER_GROUPS", [])

    context = _portal_context(
        request,
        active_tab="admin_status",
        title="Server Status",
        db_engine=_db_engine_label(),
        db_latency_ms=db_latency_ms,
        app_version=_app_version(),
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        django_version=django.get_version(),
        debug_mode=bool(settings.DEBUG),
        secure_cookies=bool(getattr(settings, "SESSION_COOKIE_SECURE", False)),
        default_palette=getattr(settings, "TABBY_DEFAULT_PALETTE", "tabby"),
        web_ui_show_django_admin=bool(getattr(settings, "WEB_UI_SHOW_DJANGO_ADMIN", False)),
        auth_mode=auth_mode,
        oidc_only=oidc_only,
        oidc_pkce=bool(getattr(settings, "OIDC_USE_PKCE", True)),
        oidc_create_user=bool(getattr(settings, "OIDC_CREATE_USER", False)),
        oidc_provider_logout=bool(getattr(settings, "OIDC_PROVIDER_LOGOUT", False)),
        oidc_match_claim=getattr(settings, "OIDC_MATCH_CLAIM", "preferred_username"),
        oidc_user_field=getattr(settings, "OIDC_USER_FIELD", "username"),
        oidc_group_sync=bool(staff_groups or super_groups),
        total_users=total_users,
        active_users=active_users,
        staff_users=staff_users,
        oidc_linked_users=oidc_linked_users,
        total_configs=total_configs,
        total_config_size=format_bytes(total_config_bytes),
        last_sync_at=last_sync_at,
    )
    return render(request, "portal/admin_status.html", context)
