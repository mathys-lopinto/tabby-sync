import base64
import hashlib
import importlib
import re
import time
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, SuspiciousOperation
from django.db import IntegrityError
from django.urls import clear_url_caches

from tabby.app.models import User, hash_token
from tabby.app.oidc import (
    TabbyOIDCBackend,
    get_discovery_document,
    normalize_discovery_url,
    resolve_oidc_setting,
)

ISSUER = "https://idp.example.com/application/o/tabby-sync/"
AUTH_ENDPOINT = "https://idp.example.com/application/o/authorize/"
TOKEN_ENDPOINT = "https://idp.example.com/application/o/token/"
USERINFO_ENDPOINT = "https://idp.example.com/application/o/userinfo/"
JWKS_ENDPOINT = "https://idp.example.com/application/o/tabby-sync/jwks/"
END_SESSION_ENDPOINT = "https://idp.example.com/application/o/tabby-sync/end-session/"
DISCOVERY_URL = f"{ISSUER}.well-known/openid-configuration"
CLIENT_ID = "tabby-sync-client"
CLIENT_SECRET = "tabby-sync-secret"


def _make_rsa_keypair(kid="key-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    public_jwk["kid"] = kid
    public_jwk["alg"] = "RS256"
    public_jwk["use"] = "sig"
    return private_key, {"keys": [public_jwk]}


def _sign_id_token(private_key, claims, kid="key-1"):
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})


def _mock_json_response(payload, status_code=200, content_type="application/json"):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = {"content-type": content_type}
    resp.json.return_value = payload
    resp.text = str(payload)
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status_code}")
    else:
        resp.raise_for_status.return_value = None
    return resp


@pytest.fixture
def oidc_keys():
    return _make_rsa_keypair()


@pytest.fixture
def oidc_enabled(settings):
    """Enable OIDC with explicit endpoints and reload URLs cleanly."""
    cache.clear()
    settings.OIDC_ENABLED = True
    settings.OIDC_PROVIDER_NAME = "Authentik"
    settings.OIDC_ONLY_LOGIN = False
    settings.OIDC_DISCOVERY_URL = ""
    settings.OIDC_ISSUER = ISSUER
    settings.OIDC_RP_CLIENT_ID = CLIENT_ID
    settings.OIDC_RP_CLIENT_SECRET = CLIENT_SECRET
    settings.OIDC_RP_SIGN_ALGO = "RS256"
    settings.OIDC_RP_SCOPES = "openid email profile"
    settings.OIDC_OP_AUTHORIZATION_ENDPOINT = AUTH_ENDPOINT
    settings.OIDC_OP_TOKEN_ENDPOINT = TOKEN_ENDPOINT
    settings.OIDC_OP_USER_ENDPOINT = USERINFO_ENDPOINT
    settings.OIDC_OP_JWKS_ENDPOINT = JWKS_ENDPOINT
    settings.OIDC_OP_END_SESSION_ENDPOINT = END_SESSION_ENDPOINT
    settings.OIDC_USE_PKCE = True
    settings.OIDC_PKCE_CODE_CHALLENGE_METHOD = "S256"
    settings.OIDC_USE_NONCE = True
    settings.OIDC_MATCH_CLAIM = "preferred_username"
    settings.OIDC_USER_FIELD = "username"
    settings.OIDC_CREATE_USER = False
    settings.OIDC_GROUPS_CLAIM = "groups"
    settings.OIDC_STAFF_GROUPS = []
    settings.OIDC_SUPERUSER_GROUPS = []
    settings.OIDC_PROVIDER_LOGOUT = False
    settings.OIDC_STORE_ID_TOKEN = False
    settings.OIDC_REDIRECT_ALLOWED_HOSTS = []
    settings.LOGIN_REDIRECT_URL = "/admin/"
    settings.LOGOUT_REDIRECT_URL = "/oidc/logged-out/"
    settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "mozilla_django_oidc"]
    settings.AUTHENTICATION_BACKENDS = [
        "tabby.app.oidc.TabbyOIDCBackend",
        "django.contrib.auth.backends.ModelBackend",
    ]

    import tabby.urls

    importlib.reload(tabby.urls)
    clear_url_caches()
    yield settings
    cache.clear()
    settings.OIDC_ENABLED = False
    importlib.reload(tabby.urls)
    clear_url_caches()


def _run_oidc_login(
    client,
    private_key,
    jwks,
    *,
    id_claims=None,
    userinfo_claims=None,
    next_url="/admin/",
    override_nonce=None,
    override_state=None,
    capture_token_post=None,
):
    """Drive the full authorize -> callback flow against the Django test client."""
    init_url = "/oidc/authenticate/"
    if next_url is not None:
        init_url = f"{init_url}?next={next_url}"
    init_resp = client.get(init_url)
    assert init_resp.status_code == 302
    parsed = urlparse(init_resp.url)
    params = parse_qs(parsed.query)
    state = params["state"][0]
    nonce = params["nonce"][0]

    now = int(time.time())
    token_claims = {
        "iss": ISSUER,
        "sub": "sub-alice-123",
        "aud": CLIENT_ID,
        "iat": now,
        "exp": now + 300,
        "nonce": override_nonce if override_nonce is not None else nonce,
    }
    if id_claims:
        token_claims.update(id_claims)

    id_token = _sign_id_token(private_key, token_claims)
    ui_payload = {
        "sub": token_claims.get("sub"),
        "preferred_username": "alice",
        "email": "alice@example.com",
    }
    if userinfo_claims is not None:
        ui_payload = userinfo_claims

    def fake_post(url, data=None, **kwargs):
        assert url == TOKEN_ENDPOINT
        if capture_token_post is not None:
            capture_token_post.update(data or {})
        return _mock_json_response({"access_token": "access-xyz", "id_token": id_token})

    def fake_get(url, **kwargs):
        if url == JWKS_ENDPOINT:
            return _mock_json_response(jwks)
        if url == USERINFO_ENDPOINT:
            return _mock_json_response(ui_payload)
        raise AssertionError(f"Unexpected GET {url}")

    cb_state = override_state if override_state is not None else state
    with (
        patch("mozilla_django_oidc.auth.requests.post", side_effect=fake_post),
        patch("mozilla_django_oidc.auth.requests.get", side_effect=fake_get),
    ):
        return client.get(f"/oidc/callback/?code=auth-code-1&state={cb_state}"), params


@pytest.mark.django_db
class TestOIDCDisabledByDefault:
    def test_oidc_routes_absent_when_disabled(self, client):
        for path in (
            "/oidc/authenticate/",
            "/oidc/callback/",
            "/oidc/logout/",
            "/oidc/logged-out/",
            "/oidc/token/",
            "/oidc/token/regenerate/",
        ):
            assert client.get(path).status_code == 404

    def test_admin_login_has_no_oidc_button_when_disabled(self, client):
        r = client.get("/admin/login/")
        assert r.status_code == 200
        assert b"oidc-login-button" not in r.content


@pytest.mark.django_db
class TestUserOIDCModelFields:
    def test_multiple_unlinked_users_allowed(self):
        u1 = User.objects.create(username="u1")
        u2 = User.objects.create(username="u2")
        assert u1.oidc_issuer is None
        assert u1.oidc_sub is None
        assert u2.oidc_sub is None

    def test_empty_strings_normalized_to_none(self):
        u1 = User.objects.create(username="u1", oidc_issuer="", oidc_sub="")
        u2 = User.objects.create(username="u2", oidc_issuer="", oidc_sub="")
        u1.refresh_from_db()
        u2.refresh_from_db()
        assert u1.oidc_issuer is None
        assert u1.oidc_sub is None
        assert u2.oidc_sub is None

    def test_duplicate_issuer_and_sub_rejected(self):
        User.objects.create(username="u1", oidc_issuer=ISSUER, oidc_sub="same-sub")
        with pytest.raises(IntegrityError):
            User.objects.create(username="u2", oidc_issuer=ISSUER, oidc_sub="same-sub")

    def test_same_sub_different_issuer_allowed(self):
        u1 = User.objects.create(username="u1", oidc_issuer="https://idp-a.example/", oidc_sub="42")
        u2 = User.objects.create(username="u2", oidc_issuer="https://idp-b.example/", oidc_sub="42")
        assert u1.pk != u2.pk


class TestOIDCDiscovery:
    def test_normalize_discovery_url(self):
        assert normalize_discovery_url("") == ""
        assert (
            normalize_discovery_url("https://idp.example.com/app/")
            == "https://idp.example.com/app/.well-known/openid-configuration"
        )
        assert (
            normalize_discovery_url("https://idp.example.com/.well-known/openid-configuration")
            == "https://idp.example.com/.well-known/openid-configuration"
        )

    def test_discovery_fetches_and_caches(self, oidc_enabled):
        oidc_enabled.OIDC_DISCOVERY_URL = ISSUER
        oidc_enabled.OIDC_OP_AUTHORIZATION_ENDPOINT = ""
        oidc_enabled.OIDC_OP_TOKEN_ENDPOINT = ""
        oidc_enabled.OIDC_OP_JWKS_ENDPOINT = ""
        oidc_enabled.OIDC_ISSUER = ""

        doc = {
            "issuer": ISSUER,
            "authorization_endpoint": AUTH_ENDPOINT,
            "token_endpoint": TOKEN_ENDPOINT,
            "userinfo_endpoint": USERINFO_ENDPOINT,
            "jwks_uri": JWKS_ENDPOINT,
            "end_session_endpoint": END_SESSION_ENDPOINT,
        }
        with patch(
            "tabby.app.oidc.requests.get", return_value=_mock_json_response(doc)
        ) as mock_get:
            assert resolve_oidc_setting("OIDC_OP_AUTHORIZATION_ENDPOINT") == AUTH_ENDPOINT
            assert resolve_oidc_setting("OIDC_OP_TOKEN_ENDPOINT") == TOKEN_ENDPOINT
            assert resolve_oidc_setting("OIDC_OP_JWKS_ENDPOINT") == JWKS_ENDPOINT
            assert resolve_oidc_setting("OIDC_ISSUER") == ISSUER
            assert mock_get.call_count == 1

    def test_explicit_endpoint_overrides_discovery(self, oidc_enabled):
        oidc_enabled.OIDC_DISCOVERY_URL = DISCOVERY_URL
        oidc_enabled.OIDC_OP_TOKEN_ENDPOINT = "https://override.example/token"
        doc = {"token_endpoint": TOKEN_ENDPOINT}
        with patch(
            "tabby.app.oidc.requests.get", return_value=_mock_json_response(doc)
        ) as mock_get:
            assert (
                resolve_oidc_setting("OIDC_OP_TOKEN_ENDPOINT") == "https://override.example/token"
            )
            mock_get.assert_not_called()

    def test_discovery_network_error_raises_improperly_configured(self, oidc_enabled):
        oidc_enabled.OIDC_DISCOVERY_URL = DISCOVERY_URL
        with (
            patch(
                "tabby.app.oidc.requests.get", side_effect=requests.ConnectionError("unreachable")
            ),
            pytest.raises(ImproperlyConfigured, match="Failed to fetch OIDC discovery"),
        ):
            get_discovery_document()

    def test_discovery_non_dict_raises_improperly_configured(self, oidc_enabled):
        oidc_enabled.OIDC_DISCOVERY_URL = DISCOVERY_URL
        with (
            patch("tabby.app.oidc.requests.get", return_value=_mock_json_response(["bad"])),
            pytest.raises(ImproperlyConfigured, match="not a JSON object"),
        ):
            get_discovery_document()

    def test_missing_required_endpoint_raises_improperly_configured(self, oidc_enabled):
        oidc_enabled.OIDC_DISCOVERY_URL = ""
        oidc_enabled.OIDC_OP_AUTHORIZATION_ENDPOINT = ""
        with pytest.raises(ImproperlyConfigured, match="OIDC_OP_AUTHORIZATION_ENDPOINT"):
            resolve_oidc_setting("OIDC_OP_AUTHORIZATION_ENDPOINT")


@pytest.mark.django_db
class TestOIDCAuthFlowAndSecurity:
    def test_full_pkce_flow_maps_existing_staff_user_and_links_identity(
        self, client, oidc_enabled, oidc_keys
    ):
        private_key, jwks = oidc_keys
        staff = User.objects.create_user(
            username="alice", email="alice@example.com", password=None, is_staff=True
        )
        token_post = {}
        resp, auth_params = _run_oidc_login(
            client, private_key, jwks, capture_token_post=token_post
        )

        assert resp.status_code == 302
        assert resp.url == "/admin/"
        assert auth_params["code_challenge_method"] == ["S256"]
        # Verify PKCE S256 challenge matches verifier sent to token endpoint.
        verifier = token_post["code_verifier"]
        expected_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        assert auth_params["code_challenge"] == [expected_challenge]

        staff.refresh_from_db()
        assert staff.oidc_issuer == ISSUER
        assert staff.oidc_sub == "sub-alice-123"
        assert client.session["oidc_authenticated"] is True
        # Can access Django admin immediately without a second login.
        assert client.get("/admin/").status_code == 200

    def test_stable_link_survives_email_and_username_change(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        staff = User.objects.create_user(
            username="alice", email="alice@example.com", password=None, is_staff=True
        )
        resp, _ = _run_oidc_login(client, private_key, jwks)
        assert resp.status_code == 302
        client.logout()

        # IdP later changes preferred_username and email; sub+iss stays the same.
        resp2, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={
                "sub": "sub-alice-123",
                "preferred_username": "alice-renamed",
                "email": "new-alice@example.com",
            },
        )
        assert resp2.status_code == 302
        assert int(client.session["_auth_user_id"]) == staff.pk

    def test_prevents_hijack_of_already_linked_user(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(
            username="alice",
            email="alice@example.com",
            is_staff=True,
            oidc_issuer=ISSUER,
            oidc_sub="original-sub",
        )
        # Attacker with a DIFFERENT sub claims preferred_username="alice".
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            id_claims={"sub": "attacker-sub"},
            userinfo_claims={"sub": "attacker-sub", "preferred_username": "alice"},
        )
        assert resp.status_code == 403
        assert "_auth_user_id" not in client.session

    def test_email_claim_mapping_is_case_insensitive(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_MATCH_CLAIM = "email"
        oidc_enabled.OIDC_USER_FIELD = "email"
        staff = User.objects.create_user(
            username="local_alice", email="Alice@Example.COM", is_staff=True
        )
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={"sub": "sub-email-1", "email": "alice@example.com"},
            id_claims={"sub": "sub-email-1"},
        )
        assert resp.status_code == 302
        assert int(client.session["_auth_user_id"]) == staff.pk

    def test_sub_claim_mapping(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_MATCH_CLAIM = "sub"
        oidc_enabled.OIDC_USER_FIELD = "username"
        staff = User.objects.create_user(username="ext-sub-99", is_staff=True)
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            id_claims={"sub": "ext-sub-99"},
            userinfo_claims={"sub": "ext-sub-99"},
        )
        assert resp.status_code == 302
        assert int(client.session["_auth_user_id"]) == staff.pk

    def test_unmapped_user_rejected_when_auto_create_off(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        resp, _ = _run_oidc_login(client, private_key, jwks)
        assert resp.status_code == 403
        assert b"Sign-in failed" in resp.content
        assert User.objects.count() == 0

    def test_auto_create_user_when_enabled(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_CREATE_USER = True
        resp, _ = _run_oidc_login(client, private_key, jwks, next_url="/admin/")
        # Non-staff user is redirected to self-service sync token page, not /admin/.
        assert resp.status_code == 302
        assert resp.url == "/oidc/token/"

        created = User.objects.get(oidc_issuer=ISSUER, oidc_sub="sub-alice-123")
        assert created.username == "alice"
        assert created.email == "alice@example.com"
        assert not created.has_usable_password()
        assert len(created.config_sync_token_hash) == 64

    def test_auto_create_resolves_username_collision(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_CREATE_USER = True
        User.objects.create_user(username="alice", oidc_issuer=ISSUER, oidc_sub="other-sub")
        resp, _ = _run_oidc_login(client, private_key, jwks)
        assert resp.status_code == 302
        created = User.objects.get(oidc_sub="sub-alice-123")
        assert created.username == "alice_1"

    def test_inactive_user_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True, is_active=False)
        resp, _ = _run_oidc_login(client, private_key, jwks)
        assert resp.status_code == 403
        assert "_auth_user_id" not in client.session

    def test_ambiguous_email_match_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_MATCH_CLAIM = "email"
        oidc_enabled.OIDC_USER_FIELD = "email"
        User.objects.create_user(username="a1", email="dup@example.com", is_staff=True)
        User.objects.create_user(username="a2", email="dup@example.com", is_staff=True)
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={"sub": "sub-alice-123", "email": "dup@example.com"},
        )
        assert resp.status_code == 403

    def test_invalid_signature_rejected(self, client, oidc_enabled, oidc_keys):
        _, jwks = oidc_keys
        wrong_key, _ = _make_rsa_keypair()
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(client, wrong_key, jwks)
        assert resp.status_code == 400
        assert "_auth_user_id" not in client.session

    def test_invalid_nonce_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(client, private_key, jwks, override_nonce="wrong-nonce")
        assert resp.status_code == 400
        assert "_auth_user_id" not in client.session

    def test_invalid_state_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(client, private_key, jwks, override_state="tampered-state")
        assert resp.status_code == 400
        assert "_auth_user_id" not in client.session

    def test_wrong_audience_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(client, private_key, jwks, id_claims={"aud": "other-client"})
        assert resp.status_code == 400

    def test_wrong_issuer_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(
            client, private_key, jwks, id_claims={"iss": "https://evil-idp.example/"}
        )
        assert resp.status_code == 400

    def test_userinfo_sub_mismatch_rejected(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={"sub": "different-sub", "preferred_username": "alice"},
        )
        assert resp.status_code == 403

    def test_open_redirect_blocked(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(client, private_key, jwks, next_url="https://evil.example/steal")
        assert resp.status_code == 302
        assert resp.url == "/admin/"

    def test_forwarded_user_headers_ignored(self, client, oidc_enabled):
        User.objects.create_user(username="alice", is_staff=True, is_superuser=True)
        r = client.get(
            "/admin/",
            HTTP_X_FORWARDED_USER="alice",
            HTTP_REMOTE_USER="alice",
            HTTP_X_AUTHENTIK_USERNAME="alice",
        )
        assert r.status_code == 302
        assert "/admin/login/" in r.url

    def test_id_token_only_when_userinfo_endpoint_unset(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_OP_USER_ENDPOINT = ""
        staff = User.objects.create_user(username="alice", is_staff=True)
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            id_claims={"preferred_username": "alice"},
        )
        assert resp.status_code == 302
        assert int(client.session["_auth_user_id"]) == staff.pk


@pytest.mark.django_db
class TestOIDCGroupRoleMapping:
    def test_groups_untouched_when_disabled(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        staff = User.objects.create_user(username="alice", is_staff=True, is_superuser=False)
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={"sub": "sub-alice-123", "preferred_username": "alice", "groups": []},
        )
        assert resp.status_code == 302
        staff.refresh_from_db()
        assert staff.is_staff is True
        assert staff.is_superuser is False

    def test_staff_and_superuser_group_sync(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_STAFF_GROUPS = ["tabby-staff"]
        oidc_enabled.OIDC_SUPERUSER_GROUPS = ["tabby-admins"]
        user = User.objects.create_user(username="alice", is_staff=False, is_superuser=False)

        # Promote to superuser + staff.
        resp, _ = _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={
                "sub": "sub-alice-123",
                "preferred_username": "alice",
                "groups": ["tabby-admins"],
            },
        )
        assert resp.status_code == 302
        user.refresh_from_db()
        assert user.is_superuser is True
        assert user.is_staff is True

        # Demote to staff only.
        client.logout()
        _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={
                "sub": "sub-alice-123",
                "preferred_username": "alice",
                "groups": ["tabby-staff"],
            },
        )
        user.refresh_from_db()
        assert user.is_superuser is False
        assert user.is_staff is True

        # Revoke all groups.
        client.logout()
        _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={
                "sub": "sub-alice-123",
                "preferred_username": "alice",
                "groups": [],
            },
        )
        user.refresh_from_db()
        assert user.is_superuser is False
        assert user.is_staff is False

    def test_superuser_group_implies_staff_when_staff_groups_unset(
        self, client, oidc_enabled, oidc_keys
    ):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_SUPERUSER_GROUPS = ["admins"]
        user = User.objects.create_user(username="alice", is_staff=False, is_superuser=False)
        _run_oidc_login(
            client,
            private_key,
            jwks,
            userinfo_claims={
                "sub": "sub-alice-123",
                "preferred_username": "alice",
                "groups": ["admins"],
            },
        )
        user.refresh_from_db()
        assert user.is_superuser is True
        assert user.is_staff is True


@pytest.mark.django_db
class TestAdminLoginAndOIDCOnly:
    def test_admin_login_renders_oidc_button(self, client, oidc_enabled):
        r = client.get("/admin/login/")
        assert r.status_code == 200
        content = r.content.decode()
        assert "Sign in with Authentik" in content
        assert "/oidc/authenticate/" in content

    def test_oidc_only_redirects_get_and_blocks_post(self, client, oidc_enabled):
        oidc_enabled.OIDC_ONLY_LOGIN = True
        r_get = client.get("/admin/login/?next=/admin/app/user/")
        assert r_get.status_code == 302
        assert r_get.url.startswith("/oidc/authenticate/?next=")

        r_post = client.post("/admin/login/", data={"username": "a", "password": "b"})
        assert r_post.status_code == 403

    def test_oidc_only_already_staff_redirects_to_admin(self, client, oidc_enabled):
        oidc_enabled.OIDC_ONLY_LOGIN = True
        staff = User.objects.create_user(username="alice", is_staff=True)
        client.force_login(staff)
        r = client.get("/admin/login/")
        assert r.status_code == 302
        assert r.url == "/admin/"

    def test_oidc_only_non_staff_shows_forbidden_without_loop(self, client, oidc_enabled):
        oidc_enabled.OIDC_ONLY_LOGIN = True
        regular = User.objects.create_user(username="bob", is_staff=False)
        client.force_login(regular)
        r = client.get("/admin/login/")
        assert r.status_code == 403
        assert b"Admin access required" in r.content
        assert b"/oidc/token/" in r.content


@pytest.mark.django_db
class TestOIDCLogout:
    def test_logout_get_disallowed(self, client, oidc_enabled):
        assert client.get("/oidc/logout/").status_code == 405

    def test_local_logout_when_provider_logout_disabled(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_ONLY_LOGIN = True
        User.objects.create_user(username="alice", is_staff=True)
        _run_oidc_login(client, private_key, jwks)
        r = client.post("/oidc/logout/")
        assert r.status_code == 302
        assert r.url == "/oidc/logged-out/"
        assert "_auth_user_id" not in client.session

        # Following the redirect lands on the static signed-out page (no auto-relogin loop).
        landing = client.get(r.url)
        assert landing.status_code == 200
        assert b"You have been signed out" in landing.content
        assert b"Sign in with Authentik" in landing.content
        assert b"Local sign-in" not in landing.content

    def test_admin_logout_does_not_relogin_under_oidc_only(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_ONLY_LOGIN = True
        User.objects.create_user(username="alice", is_staff=True)
        _run_oidc_login(client, private_key, jwks)

        r = client.post("/admin/logout/", follow=True)
        assert r.status_code == 200
        assert r.redirect_chain == [("/oidc/logged-out/", 302)]
        assert "_auth_user_id" not in client.session

    def test_provider_logout_redirects_with_id_token_hint(self, client, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        oidc_enabled.OIDC_PROVIDER_LOGOUT = True
        oidc_enabled.OIDC_STORE_ID_TOKEN = True
        User.objects.create_user(username="alice", is_staff=True)
        _run_oidc_login(client, private_key, jwks)

        # Clicking Log out in Django admin also triggers RP-initiated provider logout.
        r = client.post("/admin/logout/")
        assert r.status_code == 302
        assert r.url.startswith(END_SESSION_ENDPOINT)
        qs = parse_qs(urlparse(r.url).query)
        assert "id_token_hint" in qs
        assert qs["post_logout_redirect_uri"] == ["http://testserver/oidc/logged-out/"]
        assert "_auth_user_id" not in client.session

    def test_provider_logout_uses_client_id_without_id_token(self, client, oidc_enabled):
        oidc_enabled.OIDC_PROVIDER_LOGOUT = True
        staff = User.objects.create_user(username="alice", is_staff=True)
        client.force_login(staff)
        session = client.session
        session["oidc_authenticated"] = True
        session.save()

        r = client.post("/oidc/logout/")
        assert r.status_code == 302
        qs = parse_qs(urlparse(r.url).query)
        assert qs["client_id"] == [CLIENT_ID]
        assert "id_token_hint" not in qs


@pytest.mark.django_db
class TestSelfServiceTokenPage:
    def test_unauthenticated_redirects_to_oidc_init(self, client, oidc_enabled):
        r = client.get("/oidc/token/")
        assert r.status_code == 302
        assert r.url == "/oidc/authenticate/?next=%2Foidc%2Ftoken%2F"

        r_post = client.post("/oidc/token/regenerate/")
        assert r_post.status_code == 302
        assert r_post.url.startswith("/oidc/authenticate/")

    def test_authenticated_user_can_regenerate_and_use_new_token(
        self, client, api_client, oidc_enabled, oidc_keys
    ):
        private_key, jwks = oidc_keys
        user = User.objects.create_user(username="alice", is_staff=False)
        old_token = user._just_generated_token

        resp, _ = _run_oidc_login(client, private_key, jwks, next_url="/admin/")
        assert resp.status_code == 302
        assert resp.url == "/oidc/token/"

        # Initial load shows status, not cleartext token, and no Django Admin button.
        page = client.get("/oidc/token/")
        assert page.status_code == 200
        assert b'id="sync-token"' not in page.content
        assert b"Django Admin" not in page.content

        # Regenerate rotates token and shows it once.
        regen = client.post("/oidc/token/regenerate/", follow=True)
        assert regen.status_code == 200
        html = regen.content.decode()
        match = re.search(r'id="sync-token"[^>]*value="([0-9a-f]{128})"', html)
        assert match, "expected newly generated 128-hex sync token"
        new_token = match.group(1)
        assert new_token != old_token

        user.refresh_from_db()
        assert hash_token(new_token) == user.config_sync_token_hash

        # Reloading page no longer displays the token.
        second = client.get("/oidc/token/")
        assert b'id="sync-token"' not in second.content

        # Sync API rejects old token and accepts new token.
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_token}")
        assert api_client.get("/api/1/user").status_code == 403

        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_token}")
        r_api = api_client.get("/api/1/user")
        assert r_api.status_code == 200
        assert r_api.json()["username"] == "alice"

    def test_staff_user_sees_django_admin_link_on_token_page(self, client, oidc_enabled):
        staff = User.objects.create_user(username="alice", is_staff=True)
        client.force_login(staff)
        r = client.get("/oidc/token/")
        assert r.status_code == 200
        html = r.content.decode()
        assert "Django Admin" in html
        assert 'id="rotate-token-dialog"' in html
        assert 'data-copy-target="sync-server-url"' in html
        assert 'data-tabby-palette="tabby"' in html
        assert "0 configs" in html

    def test_token_page_shows_synced_config_summary(self, client, oidc_enabled, user, config):
        config.last_used_with_version = "1.0.215"
        config.save()
        client.force_login(user)
        r = client.get("/oidc/token/")
        assert r.status_code == 200
        html = r.content.decode()
        assert "1 config" in html
        assert "laptop" in html
        assert "1.0.215" in html


@pytest.mark.django_db
class TestSyncAPIUnchangedWithOIDCOnly:
    def test_bearer_sync_api_still_works(self, user, api_client, oidc_enabled):
        oidc_enabled.OIDC_ONLY_LOGIN = True
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {user._just_generated_token}")
        r = api_client.get("/api/1/user")
        assert r.status_code == 200
        assert r.json()["username"] == "alice"


@pytest.mark.django_db
class TestBackendEdgeCases:
    def test_invalid_user_field_raises_improperly_configured(self, oidc_enabled):
        oidc_enabled.OIDC_USER_FIELD = "password"
        backend = TabbyOIDCBackend()
        with pytest.raises(ImproperlyConfigured, match="OIDC_USER_FIELD"):
            backend.filter_users_by_claims({"iss": ISSUER, "sub": "s1", "preferred_username": "a"})

    def test_missing_sub_in_token_raises_suspicious_operation(self, oidc_enabled, oidc_keys):
        private_key, jwks = oidc_keys
        backend = TabbyOIDCBackend()
        now = int(time.time())
        token = _sign_id_token(
            private_key,
            {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 60, "nonce": "n"},
        )
        with (
            patch("mozilla_django_oidc.auth.requests.get", return_value=_mock_json_response(jwks)),
            pytest.raises(SuspiciousOperation, match="sub"),
        ):
            backend.verify_token(token, nonce="n")
