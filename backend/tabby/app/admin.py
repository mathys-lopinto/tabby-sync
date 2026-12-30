from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseNotAllowed
from django.template.response import TemplateResponse
from django.urls import path

from .models import Config, User

# Fields that grant privileges. Only superusers may edit them, otherwise a
# staff member allowed to change users could promote themselves.
PRIVILEGE_FIELDS = ("is_superuser", "groups", "user_permissions")


def _is_protected_superuser(request, obj) -> bool:
    return obj is not None and obj.is_superuser and not request.user.is_superuser


class SyncUserAdmin(UserAdmin):
    change_form_template = "admin/app/user/change_form.html"

    fieldsets = UserAdmin.fieldsets + (
        ("Tabby sync", {"fields": ("active_config", "active_version")}),
    )

    actions = ["regenerate_token"]

    # A superuser can read every config through the admin, so taking over
    # one (password, token, flags) must require being a superuser. Applying
    # it here also covers the stock password-change and delete views.
    def has_change_permission(self, request, obj=None):
        if _is_protected_superuser(request, obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if _is_protected_superuser(request, obj):
            return False
        return super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        readonly = super().get_readonly_fields(request, obj)
        if not request.user.is_superuser:
            readonly = (*readonly, *PRIVILEGE_FIELDS)
        return readonly

    # Cleartext tokens are rendered straight into the response and never
    # stored server-side (a session row would end up in DB dumps).
    def _render_token(self, request, user, token):
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "user_obj": user,
            "token": token,
        }
        return TemplateResponse(request, "admin/app/user/sync_token_shown.html", context)

    def response_add(self, request, obj, post_url_continue=None):
        token = getattr(obj, "_just_generated_token", None)
        if token:
            return self._render_token(request, obj, token)
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        # Saving a user that had no token generates one: show it.
        token = getattr(obj, "_just_generated_token", None)
        if token:
            return self._render_token(request, obj, token)
        return super().response_change(request, obj)

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/regenerate-token/",
                self.admin_site.admin_view(self.regenerate_token_view),
                name="app_user_regenerate_token",
            ),
        ]
        return custom + urls

    def regenerate_token_view(self, request, object_id):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        user = self.get_object(request, object_id)
        if user is None:
            raise Http404
        if not self.has_change_permission(request, user):
            raise PermissionDenied
        token = user.rotate_token()
        return self._render_token(request, user, token)

    @admin.action(description="Regenerate sync token (shown once)", permissions=["change"])
    def regenerate_token(self, request, queryset):
        rotated = []
        for user in queryset:
            if not self.has_change_permission(request, user):
                messages.error(
                    request,
                    f"Skipped {user.username}: only a superuser can regenerate "
                    "a superuser's sync token.",
                )
                continue
            token = user.rotate_token()
            rotated.append((user, token))
        if not rotated:
            return None
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "rotated": rotated,
        }
        return TemplateResponse(request, "admin/app/user/sync_tokens_shown.html", context)


@admin.register(Config)
class ConfigAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "modified_at")

    # Superusers' configs are off limits to other staff, like the
    # superuser accounts themselves.
    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if not request.user.is_superuser:
            queryset = queryset.filter(user__is_superuser=False)
        return queryset

    def get_readonly_fields(self, request, obj=None):
        readonly = super().get_readonly_fields(request, obj)
        if obj is not None and not request.user.is_superuser:
            # Moving a config to another account would let staff pull it
            # with their own sync token.
            readonly = (*readonly, "user")
        return readonly

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        # Nor can they create a config in a superuser's account.
        if db_field.name == "user" and not request.user.is_superuser:
            kwargs["queryset"] = User.objects.filter(is_superuser=False)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


admin.site.register(User, SyncUserAdmin)
