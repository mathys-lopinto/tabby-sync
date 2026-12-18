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

urlpatterns += [
    path("admin/", admin.site.urls),
]
