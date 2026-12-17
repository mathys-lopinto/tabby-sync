from django.urls import path

from .oidc import (
    TabbyOIDCAuthenticationCallbackView,
    TabbyOIDCAuthenticationRequestView,
    TabbyOIDCLogoutView,
    self_service_regenerate_token_view,
    self_service_token_view,
)

urlpatterns = [
    path(
        "callback/",
        TabbyOIDCAuthenticationCallbackView.as_view(),
        name="oidc_authentication_callback",
    ),
    path(
        "authenticate/",
        TabbyOIDCAuthenticationRequestView.as_view(),
        name="oidc_authentication_init",
    ),
    path("logout/", TabbyOIDCLogoutView.as_view(), name="oidc_logout"),
    path("token/", self_service_token_view, name="oidc_self_service_token"),
    path(
        "token/regenerate/",
        self_service_regenerate_token_view,
        name="oidc_self_service_regenerate_token",
    ),
]
