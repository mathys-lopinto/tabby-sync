from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from .app.urls import urlpatterns as app_urlpatterns
from .health import health

urlpatterns = [
    path("api/health", health),
    path("", include(app_urlpatterns)),
]

if settings.OIDC_ENABLED:
    from .app.oidc import oidc_admin_login_view, oidc_admin_logout_view

    urlpatterns += [
        path("oidc/", include("tabby.app.oidc_urls")),
        path("admin/login/", oidc_admin_login_view, name="oidc_admin_login"),
        path("admin/logout/", oidc_admin_logout_view, name="oidc_admin_logout"),
    ]

if settings.WEB_UI_ENABLED:
    from .app.portal import portal_root_redirect

    urlpatterns += [
        path("", portal_root_redirect, name="portal_root"),
        path("sync/", include("tabby.app.portal_urls")),
    ]

urlpatterns += [
    path("admin/", admin.site.urls),
]
