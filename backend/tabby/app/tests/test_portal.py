import importlib
import re

import pytest
from django.urls import clear_url_caches

from tabby.app.models import Config, User, hash_token
from tabby.app.portal import (
    build_config_diff,
    format_size,
    highlight_yaml,
    safe_download_filename,
)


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

    def test_highlight_yaml_tints_and_escapes_xss(self):
        assert highlight_yaml("") == ""
        sample = (
            "# top comment\n"
            "version: 7 # inline\n"
            "auto: true\n"
            "profiles:\n"
            "  - name: <script>alert(1)</script>\n"
            "  - plain-item\n"
            "empty: []\n"
            "plain text line"
        )
        rendered = str(highlight_yaml(sample))
        assert '<span class="tok-c"># top comment</span>' in rendered
        assert '<span class="tok-k">version</span>' in rendered
        assert '<span class="tok-n">7</span>' in rendered
        assert '<span class="tok-c"># inline</span>' in rendered
        assert '<span class="tok-n">true</span>' in rendered
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
        assert "<script>" not in rendered
        assert '<span class="tok-s">plain-item</span>' in rendered
        assert '<span class="tok-p">[]</span>' in rendered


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

    def test_unauthenticated_redirects_to_portal_login_when_local(self, client, portal_enabled):
        r = client.get("/sync/")
        assert r.status_code == 302
        assert r.url == "/sync/login/?next=%2Fsync%2F"

    def test_portal_login_allows_non_staff_local_users(self, client, portal_enabled):
        local_user = User.objects.create_user(username="regular", password="strong-password-123")
        r_get = client.get("/sync/login/")
        assert r_get.status_code == 200
        # Unauthenticated login page hides authenticated shell nav and mobile drawer.
        assert b'id="tabby-mobile-drawer"' not in r_get.content

        r_bad = client.post(
            "/sync/login/",
            data={"username": "regular", "password": "wrong-password"},
        )
        assert r_bad.status_code == 200
        assert b"correct username and password" in r_bad.content

        r_ok = client.post(
            "/sync/login/",
            data={"username": "regular", "password": "strong-password-123", "next": "/sync/"},
        )
        assert r_ok.status_code == 302
        assert r_ok.url == "/sync/"
        assert client.get("/sync/login/").url == "/sync/"
        assert (
            local_user.pk == client.session["_auth_user_id"]
            or int(client.session["_auth_user_id"]) == local_user.pk
        )

    def test_portal_login_hybrid_and_oidc_only(self, client, portal_with_oidc):
        # OIDC-only redirects /sync/login/ straight to OIDC authenticate.
        r_only = client.get("/sync/login/?next=/sync/")
        assert r_only.status_code == 302
        assert r_only.url == "/oidc/authenticate/?next=%2Fsync%2F"

        # Hybrid mode renders both OIDC button and local form.
        portal_with_oidc.OIDC_ONLY_LOGIN = False
        r_hybrid = client.get("/sync/login/")
        assert r_hybrid.status_code == 200
        assert b'id="portal-oidc-login-button"' in r_hybrid.content
        assert b"Sign in with Authentik" in r_hybrid.content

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
        assert "Sync Overview" in html
        assert "Connection &amp; Token" in html
        assert "laptop" in html
        assert "tabby-star is-active" in html
        # Default Overview landing should not dump raw YAML until a config is selected.
        assert 'id="config-yaml"' not in html
        assert "secret-other" not in html
        assert "/sync/admin/users/" not in html
        assert "/sync/profile/" in html
        assert "Your Profile" in html
        assert 'data-tabby-palette="tabby"' in html

    def test_profile_allows_regular_user_to_update_name_email_and_password(
        self, client, user, portal_enabled
    ):
        client.force_login(user)
        page = client.get("/sync/profile/")
        assert page.status_code == 200
        html = page.content.decode()
        assert "Profile" in html
        assert 'name="first_name"' in html
        assert 'name="password"' in html
        assert "/sync/admin/users/" not in html

        bad = client.post(
            "/sync/profile/",
            data={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "email": "not-an-email",
            },
            follow=True,
        )
        assert b"Enter a valid email address." in bad.content

        ok = client.post(
            "/sync/profile/",
            data={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "email": "ada@example.com",
                "password": "local-portal-pass-9",
                "password_confirm": "local-portal-pass-9",
            },
            follow=True,
        )
        assert b"Profile updated." in ok.content
        user.refresh_from_db()
        assert user.first_name == "Ada"
        assert user.last_name == "Lovelace"
        assert user.email == "ada@example.com"
        assert user.check_password("local-portal-pass-9")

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

        # Own config: 200 detail (YAML-tinted & HTML-escaped) + inline rename + segmented tabs.
        r_detail = client.get(f"/sync/configs/{config.pk}/")
        assert r_detail.status_code == 200
        assert b"laptop" in r_detail.content
        assert b"{&quot;x&quot;:1}" in r_detail.content
        assert b"data-inline-rename-open" in r_detail.content

        # Edit mode renders textarea, hides icon bar, and POST saves LF content.
        r_edit_page = client.get(f"/sync/configs/{config.pk}/?mode=edit")
        assert r_edit_page.status_code == 200
        assert b'id="config-yaml-editor"' in r_edit_page.content
        assert b"tabby-icon-bar" not in r_edit_page.content

        r_missing = client.post(f"/sync/configs/{config.pk}/edit/", data={}, follow=True)
        assert b"Config content is required" in r_missing.content

        r_save = client.post(
            f"/sync/configs/{config.pk}/edit/",
            data={
                "content": "version: 7\r\ntheme: dark\r\n",
                "next": f"/sync/?config={config.pk}",
            },
            follow=True,
        )
        assert r_save.status_code == 200
        assert r_save.redirect_chain[-1][0] == f"/sync/?config={config.pk}"
        assert b"Saved changes" in r_save.content
        config.refresh_from_db()
        assert config.content == "version: 7\ntheme: dark\n"

        # Restore original content for download check below.
        config.content = '{"x":1}'
        config.save()

        r_dl = client.get(f"/sync/configs/{config.pk}/download/")
        assert r_dl.status_code == 200
        assert r_dl["Content-Disposition"] == 'attachment; filename="laptop.yaml"'
        assert r_dl["X-Content-Type-Options"] == "nosniff"
        assert r_dl.content == b'{"x":1}'

        # Other user's config: 404 (no existence leak).
        assert client.get(f"/sync/configs/{other_cfg.pk}/").status_code == 404
        assert (
            client.post(f"/sync/configs/{other_cfg.pk}/edit/", data={"content": "x"}).status_code
            == 404
        )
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

    def test_home_workspace_pins_active_and_supports_inline_tabs(
        self, client, user, config, portal_enabled
    ):
        config.content = "version: 7\ntheme: dark\n"
        config.save()
        newer = Config.objects.create(
            user=user, name="newer-box", content="version: 7\ntheme: light\n"
        )
        user.active_config = config
        user.save()
        client.force_login(user)

        r = client.get("/sync/")
        html = r.content.decode()
        assert html.index(config.name) < html.index(newer.name)
        assert "Sync Overview" in html
        assert "tabby-star is-active" in html
        assert "tabby-star is-inactive" in html

        # Selecting a config opens the full-height config pane with inline rename + tabs.
        r_cfg = client.get(f"/sync/?config={config.pk}")
        cfg_html = r_cfg.content.decode()
        assert "data-inline-rename-open" in cfg_html
        assert f"/sync/?config={config.pk}&tab=edit" in cfg_html
        assert f"/sync/?config={config.pk}&tab=diff" in cfg_html

        # In-place diff tab inside the workspace.
        r_diff = client.get(f"/sync/?config={config.pk}&tab=diff&compare={newer.pk}")
        assert r_diff.status_code == 200
        diff_html = r_diff.content.decode()
        assert "-theme: dark" in diff_html
        assert "+theme: light" in diff_html
        assert "+1" in diff_html and "-1" in diff_html

        # Invalid tab falls back to view cleanly.
        r_invalid = client.get(f"/sync/?config={newer.pk}&tab=bogus")
        assert r_invalid.status_code == 200
        assert b'data-ws-panel="view"' in r_invalid.content

        # Diff tab with only one config falls back to view.
        newer.delete()
        r_single = client.get(f"/sync/?config={config.pk}&tab=diff")
        assert r_single.status_code == 200
        assert b'data-ws-panel="view"' in r_single.content

    def test_rename_config_validation_and_scoping(
        self, client, user, other_user, config, portal_enabled
    ):
        other_cfg = Config.objects.create(user=other_user, name="bobs-box", content="x: 1\n")
        client.force_login(user)

        # Empty and overly long names rejected.
        r_empty = client.post(
            f"/sync/configs/{config.pk}/rename/", data={"name": "   "}, follow=True
        )
        assert b"cannot be empty" in r_empty.content
        r_long = client.post(
            f"/sync/configs/{config.pk}/rename/", data={"name": "a" * 256}, follow=True
        )
        assert b"255 characters" in r_long.content

        # Valid rename persists.
        r_ok = client.post(
            f"/sync/configs/{config.pk}/rename/", data={"name": "work-laptop"}, follow=True
        )
        assert r_ok.status_code == 200
        config.refresh_from_db()
        assert config.name == "work-laptop"

        # Cannot rename another user's config.
        assert (
            client.post(
                f"/sync/configs/{other_cfg.pk}/rename/", data={"name": "stolen"}
            ).status_code
            == 404
        )

    def test_config_diff_between_own_configs_and_isolation(
        self, client, user, other_user, portal_enabled
    ):
        c1 = Config.objects.create(user=user, name="laptop", content="version: 7\ntheme: dark\n")
        c2 = Config.objects.create(user=user, name="desktop", content="version: 7\ntheme: light\n")
        other_cfg = Config.objects.create(user=other_user, name="bob-secret", content="secret: 1\n")
        client.force_login(user)

        r = client.get(f"/sync/configs/diff/?left={c1.pk}&right={c2.pk}&origin={c1.pk}")
        assert r.status_code == 200
        html = r.content.decode()
        assert "+1 added" in html
        assert "-1 removed" in html
        assert "-theme: dark" in html
        assert "+theme: light" in html
        assert "Back to laptop" in html
        assert f"/sync/configs/{c1.pk}/" in html
        assert f"/sync/configs/{c2.pk}/" in html
        assert "bob-secret" not in html

        # Identical configs report identical.
        c2.content = c1.content
        c2.save()
        r_same = client.get(f"/sync/configs/diff/?left={c1.pk}&right={c2.pk}")
        assert b"Identical" in r_same.content

        # Helper unit check.
        rows, added, removed = build_config_diff(c1, other_cfg)
        assert added > 0 and removed > 0 and rows

        # Non-staff passing another user's ID cannot view it.
        r_idor = client.get(f"/sync/configs/diff/?left={c1.pk}&right={other_cfg.pk}")
        assert b"secret: 1" not in r_idor.content


@pytest.mark.django_db
class TestPortalStaffViews:
    def _staff(self):
        return User.objects.create_superuser(username="admin", email="a@example.com", password="pw")

    def test_non_staff_receives_403_on_staff_views(self, client, user, portal_enabled):
        client.force_login(user)
        assert client.get("/sync/admin/users/").status_code == 403
        assert client.get("/sync/admin/configs/").status_code == 403
        assert client.post("/sync/admin/users/create/", data={"username": "x"}).status_code == 403
        assert client.post("/sync/admin/users/1/edit/", data={"email": "a@b.co"}).status_code == 403
        assert client.post("/sync/admin/users/1/delete/").status_code == 403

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
        assert f"/sync/configs/{other_cfg.pk}/?mode=edit&from=admin".encode() in r_all.content
        assert f"/sync/admin/configs/?user={other_user.pk}".encode() in r_all.content

        r_filtered = client.get(f"/sync/admin/configs/?user={other_user.pk}&q=desktop")
        assert b"desktop-bob" in r_filtered.content
        assert b"laptop" not in r_filtered.content

        # Staff can inspect (YAML-tinted) and delete another user's config.
        r_view = client.get(f"/sync/configs/{other_cfg.pk}/?from=admin")
        assert r_view.status_code == 200
        assert b"Configs" in r_view.content
        assert b'<span class="tok-k">k</span>' in r_view.content
        assert b'<span class="tok-s">v</span>' in r_view.content

        r_del = client.post(
            f"/sync/configs/{other_cfg.pk}/delete/",
            data={"next": "/sync/admin/configs/"},
        )
        assert r_del.status_code == 302
        assert r_del.url == "/sync/admin/configs/"
        assert not Config.objects.filter(pk=other_cfg.pk).exists()

    def test_staff_status_dashboard_and_non_staff_403(self, client, user, config, portal_with_oidc):
        portal_with_oidc.OIDC_RP_CLIENT_SECRET = "super-secret-client-value"
        client.force_login(user)
        assert client.get("/sync/admin/status/").status_code == 403

        staff = self._staff()
        client.force_login(staff)
        r = client.get("/sync/admin/status/")
        assert r.status_code == 200
        html = r.content.decode()
        assert "Healthy" in html
        assert "SQLite" in html
        assert "OIDC only" in html
        assert "Authentik" in html
        assert "/oidc/callback/" in html
        assert "/oidc/logged-out/" in html
        assert "App version" in html
        assert "1.0.0" in html
        assert "WEB_UI_SHOW_DJANGO_ADMIN=False" in html
        assert 'href="/api/health" target="_blank" rel="noopener"' in html
        assert 'id="tabby-mobile-drawer"' in html
        assert "data-mobile-menu-toggle" in html
        # Secrets must never appear on the status page.
        assert "super-secret-client-value" not in html

    def test_staff_can_diff_configs_across_users(self, client, user, other_user, portal_enabled):
        staff = self._staff()
        c1 = Config.objects.create(user=user, name="a-box", content="x: 1\n")
        c2 = Config.objects.create(user=other_user, name="b-box", content="x: 2\n")
        client.force_login(staff)

        r = client.get(f"/sync/configs/diff/?from=admin&left={c1.pk}&right={c2.pk}&origin={c1.pk}")
        assert r.status_code == 200
        assert b"Configs" in r.content
        assert b"Back to a-box" in r.content
        assert b"+x: 2" in r.content

        # Staff can also compare cross-user configs without explicit ?from=admin.
        r_direct = client.get(f"/sync/configs/diff/?left={c1.pk}&right={c2.pk}")
        assert r_direct.status_code == 200
        assert b"+x: 2" in r_direct.content

    def test_staff_edit_delete_and_optional_django_admin_link(self, client, user, portal_enabled):
        boss = self._staff()
        ops = User.objects.create_user(username="ops", password="ops-password-1", is_staff=True)
        synced = Config.objects.create(user=user, name="alice-box", content="k: v\n")
        client.force_login(ops)

        page = client.get("/sync/admin/users/").content.decode()
        assert "create-user-dialog" in page
        assert 'name="password"' in page
        assert "Django Admin" not in page
        assert f"/sync/admin/users/{user.pk}/" in page
        assert f"/sync/admin/users/{boss.pk}/delete/" not in page
        assert f'aria-label="Actions for {boss.username}"' not in page

        detail = client.get(f"/sync/admin/users/{user.pk}/")
        assert detail.status_code == 200
        detail_html = detail.content.decode()
        assert "Access roles" in detail_html
        assert "Groups" in detail_html
        assert "OIDC identity" in detail_html
        assert "Tabby sync" in detail_html
        assert 'name="active_config"' in detail_html

        # A staff user cannot edit, rotate, unlink, disable, or delete a superuser.
        blocked = client.post(
            f"/sync/admin/users/{boss.pk}/edit/",
            data={"email": "hacked@example.com", "is_staff": "1"},
            follow=True,
        )
        assert b"Only a superuser can manage a superuser account." in blocked.content
        boss.refresh_from_db()
        assert boss.email == "a@example.com"
        token_hash = boss.config_sync_token_hash
        rotated = client.post(f"/sync/admin/users/{boss.pk}/rotate-token/", follow=True)
        assert b"Only a superuser can manage a superuser account." in rotated.content
        boss.refresh_from_db()
        assert boss.config_sync_token_hash == token_hash
        assert (
            b"Only a superuser can manage a superuser account."
            in client.post(f"/sync/admin/users/{boss.pk}/toggle-active/", follow=True).content
        )
        boss.oidc_issuer = "https://idp.example/"
        boss.oidc_sub = "boss-sub"
        boss.save()
        assert (
            b"Only a superuser can manage a superuser account."
            in client.post(f"/sync/admin/users/{boss.pk}/unlink-oidc/", follow=True).content
        )
        boss.refresh_from_db()
        assert boss.oidc_sub == "boss-sub"
        assert boss.is_active is True
        assert (
            b"Only a superuser can manage a superuser account."
            in client.post(f"/sync/admin/users/{boss.pk}/delete/", follow=True).content
        )
        assert User.objects.filter(pk=boss.pk).exists()

        # Invalid email and a mismatched or weak password do not save anything.
        original_email = user.email
        bad_email = client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={"email": "not-an-email", "is_staff": "1"},
            follow=True,
        )
        assert b"Enter a valid email address." in bad_email.content
        mismatch = client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "email": "alice@example.com",
                "password": "correct-horse-battery",
                "password_confirm": "different-horse-battery",
                "is_staff": "1",
            },
            follow=True,
        )
        assert b"Passwords do not match." in mismatch.content
        weak = client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "email": "alice@example.com",
                "password": "short",
                "password_confirm": "short",
                "is_superuser": "1",
            },
            follow=True,
        )
        assert b"at least 8 characters" in weak.content
        user.refresh_from_db()
        assert user.email == original_email
        assert user.is_staff is False
        assert user.is_superuser is False
        assert user.password == ""
        assert not user.check_password("short")
        assert not user.check_password("correct-horse-battery")

        # Staff can edit profile + staff role, but a forged superuser flag is ignored.
        edited = client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "first_name": "Alice",
                "last_name": "Example",
                "email": "alice@example.com",
                "is_active": "1",
                "is_staff": "1",
                "is_superuser": "1",
            },
            follow=True,
        )
        assert b"Updated user" in edited.content
        user.refresh_from_db()
        assert user.first_name == "Alice"
        assert user.last_name == "Example"
        assert user.email == "alice@example.com"
        assert user.is_active is True
        assert user.is_staff is True
        assert user.is_superuser is False

        page = client.get("/sync/admin/users/").content.decode()
        assert "Alice Example" in page
        assert "Local Unset" in page
        assert "Joined:" in page

        detail_after = client.get(f"/sync/admin/users/{user.pk}/").content.decode()
        assert "Access roles" in detail_after
        assert 'name="is_active"' in detail_after
        assert 'name="is_staff"' in detail_after
        assert 'name="is_superuser"' not in detail_after  # ops is staff, not superuser
        assert f'value="{synced.pk}"' in detail_after

        # Clearing the email and leaving the password blank keeps the password unchanged.
        client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "first_name": "Alice",
                "last_name": "Example",
                "email": "",
                "is_active": "1",
                "is_staff": "1",
            },
        )
        user.refresh_from_db()
        assert user.email == ""
        assert user.first_name == "Alice"
        assert user.password == ""

        # Own role flags are ignored, but a local password can be set.
        self_edit = client.post(
            f"/sync/admin/users/{ops.pk}/edit/",
            data={
                "first_name": "Ops",
                "last_name": "User",
                "email": "ops@example.com",
                "password": "local-portal-pass-9",
                "password_confirm": "local-portal-pass-9",
                "is_staff": "",
                "is_superuser": "1",
            },
            follow=True,
        )
        assert b"Updated user" in self_edit.content
        ops.refresh_from_db()
        assert ops.first_name == "Ops"
        assert ops.email == "ops@example.com"
        assert ops.is_staff is True
        assert ops.is_superuser is False
        assert ops.check_password("local-portal-pass-9")

        # A superuser can grant superuser (which implies staff) and delete the account.
        client.force_login(boss)
        promoted = client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "first_name": "Alice",
                "last_name": "Example",
                "email": "alice@example.com",
                "is_active": "1",
                "is_superuser": "1",
            },
            follow=True,
        )
        assert b"Updated user" in promoted.content
        user.refresh_from_db()
        assert user.is_superuser is True
        assert user.is_staff is True

        client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "first_name": "Alice",
                "last_name": "Example",
                "email": "alice@example.com",
                "is_active": "1",
                "is_staff": "1",
            },
        )
        user.refresh_from_db()
        assert user.is_superuser is False
        assert user.is_staff is True

        assert (
            b"cannot delete your own account"
            in client.post(f"/sync/admin/users/{boss.pk}/delete/", follow=True).content
        )
        assert User.objects.filter(pk=boss.pk).exists()

        removed = client.post(f"/sync/admin/users/{user.pk}/delete/", follow=True)
        assert b"Deleted user" in removed.content
        assert not User.objects.filter(pk=user.pk).exists()
        assert not Config.objects.filter(pk=synced.pk).exists()

        portal_enabled.WEB_UI_SHOW_DJANGO_ADMIN = True
        client.force_login(boss)
        listed = client.get("/sync/admin/users/").content.decode()
        home = client.get("/sync/").content.decode()
        assert "Open in Django Admin" in listed
        assert "Django Admin" in home

    def test_staff_groups_and_config_create(self, client, user, portal_enabled):
        from django.contrib.auth.models import Group, Permission

        staff = User.objects.create_user(username="ops2", password="ops-password-1", is_staff=True)
        client.force_login(staff)

        assert "/sync/admin/groups/" in client.get("/sync/").content.decode()
        groups_page = client.get("/sync/admin/groups/")
        assert groups_page.status_code == 200
        assert b"No groups yet" in groups_page.content or b"Groups" in groups_page.content

        created = client.post(
            "/sync/admin/groups/create/",
            data={"name": "editors"},
            follow=True,
        )
        assert b"Created group" in created.content
        group = Group.objects.get(name="editors")
        assert b"editors" in client.get(f"/sync/admin/groups/{group.pk}/").content

        perm = Permission.objects.first()
        assert perm is not None
        client.post(
            f"/sync/admin/groups/{group.pk}/edit/",
            data={"name": "editors", "permissions": [str(perm.pk)]},
        )
        group.refresh_from_db()
        assert list(group.permissions.all()) == [perm]

        client.post(
            f"/sync/admin/users/{user.pk}/edit/",
            data={
                "username": user.username,
                "first_name": "A",
                "last_name": "B",
                "email": "a@example.com",
                "is_active": "1",
                "groups": ["", str(group.pk)],
            },
        )
        user.refresh_from_db()
        assert group in user.groups.all()

        cfg_create = client.post(
            "/sync/admin/configs/create/",
            data={
                "user": str(user.pk),
                "name": "staff-made",
                "content": "theme: dark\n",
            },
            follow=True,
        )
        assert cfg_create.status_code == 200
        assert Config.objects.filter(user=user, name="staff-made").exists()
        assert b"theme" in cfg_create.content
