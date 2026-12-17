from django.urls import path

from .portal import (
    portal_admin_configs,
    portal_admin_status,
    portal_admin_user_create,
    portal_admin_user_rotate_token,
    portal_admin_user_toggle_active,
    portal_admin_user_unlink_oidc,
    portal_admin_users,
    portal_config_delete,
    portal_config_detail,
    portal_config_diff,
    portal_config_download,
    portal_config_edit,
    portal_config_rename,
    portal_config_set_active,
    portal_home,
    portal_login,
    portal_regenerate_token,
)

urlpatterns = [
    path("", portal_home, name="portal_home"),
    path("login/", portal_login, name="portal_login"),
    path("token/regenerate/", portal_regenerate_token, name="portal_regenerate_token"),
    path("configs/diff/", portal_config_diff, name="portal_config_diff"),
    path("configs/<int:pk>/", portal_config_detail, name="portal_config_detail"),
    path("configs/<int:pk>/edit/", portal_config_edit, name="portal_config_edit"),
    path("configs/<int:pk>/download/", portal_config_download, name="portal_config_download"),
    path("configs/<int:pk>/rename/", portal_config_rename, name="portal_config_rename"),
    path("configs/<int:pk>/set-active/", portal_config_set_active, name="portal_config_set_active"),
    path("configs/<int:pk>/delete/", portal_config_delete, name="portal_config_delete"),
    path("admin/users/", portal_admin_users, name="portal_admin_users"),
    path("admin/users/create/", portal_admin_user_create, name="portal_admin_user_create"),
    path(
        "admin/users/<int:pk>/rotate-token/",
        portal_admin_user_rotate_token,
        name="portal_admin_user_rotate_token",
    ),
    path(
        "admin/users/<int:pk>/toggle-active/",
        portal_admin_user_toggle_active,
        name="portal_admin_user_toggle_active",
    ),
    path(
        "admin/users/<int:pk>/unlink-oidc/",
        portal_admin_user_unlink_oidc,
        name="portal_admin_user_unlink_oidc",
    ),
    path("admin/configs/", portal_admin_configs, name="portal_admin_configs"),
    path("admin/status/", portal_admin_status, name="portal_admin_status"),
]
