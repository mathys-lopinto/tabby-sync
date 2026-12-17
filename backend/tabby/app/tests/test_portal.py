import importlib
import re

import pytest
from django.urls import clear_url_caches

from tabby.app.models import Config, User, hash_token
from tabby.app.portal import format_size, safe_download_filename


@pytest.fixture
def portal_enabled(settings):
    """Enable WEB_UI_ENABLED (without OIDC) and reload URLs cleanly."""
    settings.WEB_UI_ENABLED = True
    settings.OIDC_ENABLED = False
    settings.LOGIN_REDIRECT_URL = "/sync/"

    import tabby.urls

    importlib.reload(tabby.urls)
    clear_url_caches()
    yield settings
    settings.WEB_UI_ENABLED = False
    importlib.reload(tabby.urls)
    clear_url_caches()


@pytest.fixture
def portal_with_oidc(settings):
    """Enable both WEB_UI_ENABLED and OIDC_ENABLED."""
    settings.WEB_UI_ENABLED = True
    settings.OIDC_ENABLED = True
    settings.OIDC_ONLY_LOGIN = True
    settings.OIDC_PROVIDER_NAME = "Authentik"
    settings.LOGIN_REDIRECT_URL = "/sync/"
    settings.LOGOUT_REDIRECT_URL = "/oidc/logged-out/"

    import tabby.urls

    importlib.reload(tabby.urls)
    clear_url_caches()
    yield settings
    settings.WEB_UI_ENABLED = False
    settings.OIDC_ENABLED = False
    settings.OIDC_ONLY_LOGIN = False
    importlib.reload(tabby.urls)
    clear_url_caches()


class TestPortalHelpers:
    def test_format_size(self):
        assert format_size("") == "0 B"
        assert format_size("abc") == "3 B"
        assert format_size("x" * 2048) == "2.0 KB"
        assert format_size("x" * (2 * 1024 * 1024)) == "2.0 MB"

    def test_safe_download_filename(self):
        assert safe_download_filename("work-laptop") == "work-laptop.yaml"
        assert safe_download_filename("my.yml") == "my.yml"
        assert safe_download_filename("../../etc/passwd") == "etc-passwd.yaml"
        assert safe_download_filename("   ") == "config.yaml"


@pytest.mark.django_db
class TestPortalDisabledByDefault:
    def test_portal_routes_absent_when_disabled(self, client):
        assert client.get("/").status_code == 404
        assert client.get("/sync/").status_code == 404
        assert client.get("/sync/admin/users/").status_code == 404
        assert client.get("/sync/admin/configs/").status_code == 404


@pytest.mark.django_db
class TestPortalAuthAndRouting:
    def test_root_redirects_to_sync_home(self, client, portal_enabled):
        r = client.get("/")
        assert r.status_code == 302
        assert r.url == "/sync/"

    def test_unauthenticated_redirects_to_admin_login_when_local(self, client, portal_enabled):
        r = client.get("/sync/")
        assert r.status_code == 302
        assert r.url == "/admin/login/?next=%2Fsync%2F"

    def test_unauthenticated_redirects_to_oidc_when_oidc_only(self, client, portal_with_oidc):
        r = client.get("/sync/")
        assert r.status_code == 302
        assert r.url == "/oidc/authenticate/?next=%2Fsync%2F"

    def test_oidc_token_url_redirects_to_portal_home(self, client, user, portal_with_oidc):
        client.force_login(user)
        r = client.get("/oidc/token/")
        assert r.status_code == 302
        assert r.url == "/sync/"


@pytest.mark.django_db
class TestMySyncHomeAndConfigs:
    def test_home_renders_user_configs_and_hides_staff_tabs_for_regular_user(
        self, client, user, other_user, config, portal_enabled
    ):
        Config.objects.create(user=other_user, name="secret-other", content="other: 1")
        user.active_config = config
        user.save()
        client.force_login(user)

        r = client.get("/sync/")
        assert r.status_code == 200
        html = r.content.decode()
        assert "Connection &amp; Token" in html
        assert "laptop" in html
        assert "secret-other" not in html
        assert "/sync/admin/users/" not in html
        assert 'data-tabby-palette="tabby"' in html

    def test_regenerate_token_shows_once_and_updates_bearer_auth(
        self, client, api_client, user, portal_enabled
    ):
        old_token = user._just_generated_token
        client.force_login(user)

        r = client.post("/sync/token/regenerate/", follow=True)
        assert r.status_code == 200
        html = r.content.decode()
        match = re.search(r'id="sync-token"[^>]*value="([0-9a-f]{128})"', html)
        assert match, "expected newly generated 128-hex sync token"
        new_token = match.group(1)
        assert new_token != old_token

        user.refresh_from_db()
        assert hash_token(new_token) == user.config_sync_token_hash

        # Second load discards token.
        r2 = client.get("/sync/")
        assert b'id="sync-token"' not in r2.content

        # Bearer sync API reflects rotation immediately.
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_token}")
        assert api_client.get("/api/1/user").status_code == 200

    def test_config_detail_and_download_scoped_to_owner(
        self, client, user, other_user, config, portal_enabled
    ):
        other_cfg = Config.objects.create(user=other_user, name="bobs-box", content="version: 7\n")
        client.force_login(user)

        # Own config: 200 detail (HTML-escaped to prevent XSS) + downloadable YAML attachment.
        r_detail = client.get(f"/sync/configs/{config.pk}/")
        assert r_detail.status_code == 200
        assert b"laptop" in r_detail.content
        assert b"{&quot;x&quot;:1}" in r_detail.content

        r_dl = client.get(f"/sync/configs/{config.pk}/download/")
        assert r_dl.status_code == 200
        assert r_dl["Content-Disposition"] == 'attachment; filename="laptop.yaml"'
        assert r_dl["X-Content-Type-Options"] == "nosniff"
        assert r_dl.content == b'{"x":1}'

        # Other user's config: 404 (no existence leak).
        assert client.get(f"/sync/configs/{other_cfg.pk}/").status_code == 404
        assert client.get(f"/sync/configs/{other_cfg.pk}/download/").status_code == 404
        assert client.post(f"/sync/configs/{other_cfg.pk}/set-active/").status_code == 404
        assert client.post(f"/sync/configs/{other_cfg.pk}/delete/").status_code == 404

    def test_set_active_and_delete_own_config(self, client, user, config, portal_enabled):
        second = Config.objects.create(user=user, name="desktop", content="version: 7")
        client.force_login(user)

        r_act = client.post(f"/sync/configs/{second.pk}/set-active/")
        assert r_act.status_code == 302
        assert r_act.url == "/sync/"
        user.refresh_from_db()
        assert user.active_config_id == second.pk

        # Open redirect in next is ignored.
        r_del = client.post(
            f"/sync/configs/{second.pk}/delete/",
            data={"next": "https://evil.example/phish"},
        )
        assert r_del.status_code == 302
        assert r_del.url == "/sync/"
        assert not Config.objects.filter(pk=second.pk).exists()
        user.refresh_from_db()
        assert user.active_config is None


@pytest.mark.django_db
class TestPortalStaffViews:
    def _staff(self):
        return User.objects.create_superuser(username="admin", email="a@example.com", password="pw")

    def test_non_staff_receives_403_on_staff_views(self, client, user, portal_enabled):
        client.force_login(user)
        assert client.get("/sync/admin/users/").status_code == 403
        assert client.get("/sync/admin/configs/").status_code == 403
        assert client.post("/sync/admin/users/create/", data={"username": "x"}).status_code == 403

    def test_staff_users_list_search_and_filters(self, client, user, other_user, portal_enabled):
        staff = self._staff()
        user.oidc_issuer = "https://idp.example/"
        user.oidc_sub = "sub-alice"
        user.save()
        other_user.is_active = False
        other_user.save()
        client.force_login(staff)

        r = client.get("/sync/admin/users/")
        assert r.status_code == 200
        html = r.content.decode()
        assert "alice" in html
        assert "bob" in html
        assert "admin" in html

        assert b"alice" in client.get("/sync/admin/users/?filter=oidc").content
        assert b"bob" not in client.get("/sync/admin/users/?filter=oidc").content
        assert b"bob" in client.get("/sync/admin/users/?filter=inactive").content
        assert b"admin" in client.get("/sync/admin/users/?filter=staff").content
        assert b"bob" in client.get("/sync/admin/users/?filter=local&q=bo").content
        assert client.get("/sync/admin/users/?filter=unknown").status_code == 200

    def test_staff_create_user_rotate_toggle_and_unlink(self, client, portal_enabled):
        staff = self._staff()
        client.force_login(staff)

        # Validation errors handled gracefully.
        r_empty = client.post("/sync/admin/users/create/", data={"username": ""}, follow=True)
        assert b"Username is required" in r_empty.content

        r_bad = client.post(
            "/sync/admin/users/create/", data={"username": "bad name!"}, follow=True
        )
        assert b"Username may only contain" in r_bad.content

        # Create valid sync user -> displays one-time token.
        r_ok = client.post(
            "/sync/admin/users/create/",
            data={"username": "charlie", "email": "c@example.com"},
            follow=True,
        )
        assert r_ok.status_code == 200
        created = User.objects.get(username="charlie")
        assert not created.has_usable_password()
        match = re.search(
            r'id="admin-issued-token"[^>]*value="([0-9a-f]{128})"', r_ok.content.decode()
        )
        assert match
        assert hash_token(match.group(1)) == created.config_sync_token_hash

        # Duplicate username rejected cleanly.
        r_dup = client.post("/sync/admin/users/create/", data={"username": "charlie"}, follow=True)
        assert b"already exists" in r_dup.content

        # Rotate token for target user.
        old_hash = created.config_sync_token_hash
        r_rot = client.post(f"/sync/admin/users/{created.pk}/rotate-token/", follow=True)
        assert r_rot.status_code == 200
        created.refresh_from_db()
        assert created.config_sync_token_hash != old_hash

        # Toggle active (cannot disable self).
        r_self = client.post(f"/sync/admin/users/{staff.pk}/toggle-active/", follow=True)
        assert b"cannot disable your own account" in r_self.content
        staff.refresh_from_db()
        assert staff.is_active is True

        client.post(f"/sync/admin/users/{created.pk}/toggle-active/")
        created.refresh_from_db()
        assert created.is_active is False

        # Unlink OIDC identity (404 when none, succeeds when present).
        assert client.post(f"/sync/admin/users/{created.pk}/unlink-oidc/").status_code == 404
        created.oidc_issuer = "https://idp.example/"
        created.oidc_sub = "sub-c"
        created.save()
        r_unlink = client.post(f"/sync/admin/users/{created.pk}/unlink-oidc/", follow=True)
        assert r_unlink.status_code == 200
        created.refresh_from_db()
        assert created.oidc_sub is None
        assert created.oidc_issuer is None

    def test_staff_all_configs_search_filter_inspect_and_delete(
        self, client, user, other_user, config, portal_enabled
    ):
        staff = self._staff()
        other_cfg = Config.objects.create(user=other_user, name="desktop-bob", content="k: v\n")
        client.force_login(staff)

        r_all = client.get("/sync/admin/configs/")
        assert r_all.status_code == 200
        assert b"laptop" in r_all.content
        assert b"desktop-bob" in r_all.content

        r_filtered = client.get(f"/sync/admin/configs/?user={other_user.pk}&q=desktop")
        assert b"desktop-bob" in r_filtered.content
        assert b"laptop" not in r_filtered.content

        # Staff can inspect and delete another user's config.
        r_view = client.get(f"/sync/configs/{other_cfg.pk}/?from=admin")
        assert r_view.status_code == 200
        assert b"Back to All Configs" in r_view.content
        assert b"k: v" in r_view.content

        r_del = client.post(
            f"/sync/configs/{other_cfg.pk}/delete/",
            data={"next": "/sync/admin/configs/"},
        )
        assert r_del.status_code == 302
        assert r_del.url == "/sync/admin/configs/"
        assert not Config.objects.filter(pk=other_cfg.pk).exists()
