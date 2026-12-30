import re

import pytest
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.contrib.sessions.models import Session

from tabby.app.admin import SyncUserAdmin
from tabby.app.models import Config, User, hash_token


@pytest.mark.django_db
class TestSyncUserAdminRegistration:
    def test_user_is_registered(self):
        assert User in admin.site._registry
        assert isinstance(admin.site._registry[User], SyncUserAdmin)

    def test_config_is_registered(self):
        assert Config in admin.site._registry

    def test_tabby_sync_fieldset_present(self):
        ma = admin.site._registry[User]
        names = [name for name, _ in ma.fieldsets]
        assert "Tabby sync" in names

    def test_tabby_sync_fieldset_does_not_expose_token(self):
        ma = admin.site._registry[User]
        sync_fieldset = next(opts for name, opts in ma.fieldsets if name == "Tabby sync")
        # The cleartext token cannot be displayed; the hash should not
        # be on a form either, since it would let staff overwrite it
        # with arbitrary values.
        assert "config_sync_token" not in sync_fieldset["fields"]
        assert "config_sync_token_hash" not in sync_fieldset["fields"]
        assert "active_config" in sync_fieldset["fields"]
        assert "active_version" in sync_fieldset["fields"]

    def test_regenerate_action_is_registered(self):
        ma = admin.site._registry[User]
        assert "regenerate_token" in ma.actions


TOKEN_RE = re.compile(r'value="([0-9a-f]{128})"')


def _tokens_in(response):
    return TOKEN_RE.findall(response.content.decode())


def _cleartext_in_sessions(token):
    return any(token in str(s.get_decoded()) for s in Session.objects.all())


@pytest.fixture
def superuser(db):
    return User.objects.create_superuser(username="root", password="s3cret!", email="r@x")


@pytest.fixture
def admin_client(client, superuser):
    client.force_login(superuser)
    return client


@pytest.mark.django_db
class TestTokenDisplay:
    """New tokens are rendered once in the response and never stored in
    clear text server-side (sessions end up in database dumps)."""

    def test_regenerate_shows_token_once_without_storing_it(self, admin_client, user):
        r = admin_client.post(f"/admin/app/user/{user.pk}/regenerate-token/")
        assert r.status_code == 200
        [token] = _tokens_in(r)
        user.refresh_from_db()
        assert hash_token(token) == user.config_sync_token_hash
        assert not _cleartext_in_sessions(token)

    def test_regenerate_returns_404_for_unknown_user(self, admin_client):
        assert admin_client.post("/admin/app/user/99999/regenerate-token/").status_code == 404

    @pytest.mark.parametrize("button", ["_save", "_continue", "_addanother"])
    def test_add_user_shows_token(self, admin_client, button):
        r = admin_client.post(
            "/admin/app/user/add/",
            data={
                "username": "charlie",
                "password1": "S3cret!pwd",
                "password2": "S3cret!pwd",
                "usable_password": "true",
                button: "1",
            },
        )
        assert r.status_code == 200
        [token] = _tokens_in(r)
        new_user = User.objects.get(username="charlie")
        assert hash_token(token) == new_user.config_sync_token_hash
        assert not _cleartext_in_sessions(token)

    def test_saving_user_without_token_shows_the_generated_one(self, admin_client):
        legacy = User.objects.create(username="legacy")
        User.objects.filter(pk=legacy.pk).update(config_sync_token_hash="")
        r = admin_client.post(
            f"/admin/app/user/{legacy.pk}/change/",
            data={
                "username": "legacy",
                "is_active": "on",
                "date_joined_0": "2026-01-01",
                "date_joined_1": "00:00:00",
            },
        )
        assert r.status_code == 200, r.content[:500]
        [token] = _tokens_in(r)
        legacy.refresh_from_db()
        assert hash_token(token) == legacy.config_sync_token_hash
        assert not _cleartext_in_sessions(token)

    def test_regular_change_keeps_normal_redirect(self, admin_client, user):
        r = admin_client.post(
            f"/admin/app/user/{user.pk}/change/",
            data={
                "username": "alice",
                "is_active": "on",
                "date_joined_0": "2026-01-01",
                "date_joined_1": "00:00:00",
            },
        )
        assert r.status_code == 302

    def test_bulk_action_lists_tokens_without_storing_them(self, admin_client, user, other_user):
        r = admin_client.post(
            "/admin/app/user/",
            {"action": "regenerate_token", "_selected_action": [user.pk, other_user.pk]},
        )
        assert r.status_code == 200
        tokens = _tokens_in(r)
        assert len(tokens) == 2
        user.refresh_from_db()
        other_user.refresh_from_db()
        assert {hash_token(t) for t in tokens} == {
            user.config_sync_token_hash,
            other_user.config_sync_token_hash,
        }
        assert not any(_cleartext_in_sessions(t) for t in tokens)
        assert "messages" not in r.cookies

    def test_button_rendered_on_change_form(self, admin_client, user):
        r = admin_client.get(f"/admin/app/user/{user.pk}/change/")
        assert r.status_code == 200
        assert f"/admin/app/user/{user.pk}/regenerate-token/" in r.content.decode()
        assert b"Regenerate sync token" in r.content

    def test_button_absent_on_add_form(self, admin_client):
        r = admin_client.get("/admin/app/user/add/")
        assert r.status_code == 200
        # No `original` in context on the add form, so no button.
        assert b"Regenerate sync token" not in r.content

    def test_regenerate_url_requires_staff(self, client, user):
        r = client.post(f"/admin/app/user/{user.pk}/regenerate-token/")
        assert r.status_code == 302
        assert "/login" in r.url

    def test_regenerate_rejects_get(self, admin_client, user):
        original = user.config_sync_token_hash
        assert admin_client.get(f"/admin/app/user/{user.pk}/regenerate-token/").status_code == 405
        user.refresh_from_db()
        assert user.config_sync_token_hash == original

    def test_regenerate_requires_csrf_token(self, superuser, user):
        from django.test import Client

        c = Client(enforce_csrf_checks=True)
        c.force_login(superuser)
        assert c.post(f"/admin/app/user/{user.pk}/regenerate-token/").status_code == 403


@pytest.mark.django_db
class TestLimitedStaff:
    """Staff with partial permissions must not reach superusers: not their
    token, password, flags or configs, and not superuser rights for
    themselves. Superuser-only setups see no difference."""

    def _staff(self, client, *perms):
        staff = User.objects.create_user(username="intern", password="x", is_staff=True)
        for codename in perms:
            staff.user_permissions.add(Permission.objects.get(codename=codename))
        client.force_login(staff)
        return staff

    def test_staff_without_permissions_cannot_regenerate(self, client, user):
        self._staff(client)
        original = user.config_sync_token_hash
        assert client.post(f"/admin/app/user/{user.pk}/regenerate-token/").status_code == 403
        user.refresh_from_db()
        assert user.config_sync_token_hash == original

    def test_view_only_staff_cannot_regenerate_or_run_action(self, client, user):
        self._staff(client, "view_user")
        original = user.config_sync_token_hash
        assert client.post(f"/admin/app/user/{user.pk}/regenerate-token/").status_code == 403
        r = client.post(
            "/admin/app/user/",
            {"action": "regenerate_token", "_selected_action": [user.pk]},
            follow=True,
        )
        assert not _tokens_in(r)
        user.refresh_from_db()
        assert user.config_sync_token_hash == original

    def test_change_user_staff_manages_regular_user_token(self, client, user):
        self._staff(client, "view_user", "change_user")
        r = client.post(f"/admin/app/user/{user.pk}/regenerate-token/")
        [token] = _tokens_in(r)
        user.refresh_from_db()
        assert hash_token(token) == user.config_sync_token_hash

    def test_change_user_staff_cannot_take_superuser_token(self, client, superuser):
        self._staff(client, "view_user", "change_user")
        original = superuser.config_sync_token_hash
        assert client.post(f"/admin/app/user/{superuser.pk}/regenerate-token/").status_code == 403
        r = client.post(
            "/admin/app/user/",
            {"action": "regenerate_token", "_selected_action": [superuser.pk]},
            follow=True,
        )
        assert not _tokens_in(r)
        assert "only a superuser" in r.content.decode()
        superuser.refresh_from_db()
        assert superuser.config_sync_token_hash == original

    def test_change_user_staff_cannot_reset_superuser_password(self, client, superuser):
        self._staff(client, "view_user", "change_user")
        r = client.post(
            f"/admin/app/user/{superuser.pk}/password/",
            {"password1": "Pwn3d-passw0rd!", "password2": "Pwn3d-passw0rd!"},
        )
        assert r.status_code == 403
        superuser.refresh_from_db()
        assert superuser.check_password("s3cret!")

    def test_change_user_staff_cannot_edit_or_delete_superuser(self, client, superuser):
        self._staff(client, "view_user", "change_user", "delete_user")
        client.post(
            f"/admin/app/user/{superuser.pk}/change/",
            {
                "username": "renamed",
                "is_active": "",
                "date_joined_0": "2026-01-01",
                "date_joined_1": "00:00:00",
            },
        )
        assert (
            client.post(f"/admin/app/user/{superuser.pk}/delete/", {"post": "yes"}).status_code
            == 403
        )
        superuser.refresh_from_db()
        assert superuser.username == "root"
        assert superuser.is_active

    def test_change_user_staff_cannot_promote_themselves(self, client):
        staff = self._staff(client, "view_user", "change_user")
        client.post(
            f"/admin/app/user/{staff.pk}/change/",
            {
                "username": "intern",
                "is_active": "on",
                "is_staff": "on",
                "is_superuser": "on",
                "user_permissions": [Permission.objects.get(codename="delete_user").pk],
                "date_joined_0": "2026-01-01",
                "date_joined_1": "00:00:00",
            },
        )
        staff.refresh_from_db()
        assert staff.is_superuser is False
        assert not staff.user_permissions.filter(codename="delete_user").exists()

    def test_superuser_keeps_full_control(self, admin_client, superuser):
        other = User.objects.create_superuser(username="root2", password="x", email="r2@x")
        original = other.config_sync_token_hash
        assert admin_client.post(f"/admin/app/user/{other.pk}/regenerate-token/").status_code == 200
        other.refresh_from_db()
        assert other.config_sync_token_hash != original
        r = admin_client.get(f"/admin/app/user/{other.pk}/change/")
        assert b'name="is_superuser"' in r.content

    def test_config_staff_cannot_see_superuser_configs(self, client, superuser, user):
        Config.objects.create(user=superuser, name="root-prod", content='{"ssh":"secret"}')
        regular = Config.objects.create(user=user, name="alice-laptop")
        self._staff(client, "view_config", "change_config", "add_config")
        listing = client.get("/admin/app/config/").content.decode()
        assert "root-prod" not in listing
        assert "alice-laptop" in listing
        su_cfg = Config.objects.get(name="root-prod")
        assert client.get(f"/admin/app/config/{su_cfg.pk}/change/").status_code in (302, 404)
        # Regular configs stay manageable, but cannot be moved to another account.
        r = client.get(f"/admin/app/config/{regular.pk}/change/")
        assert r.status_code == 200
        assert b'name="user"' not in r.content

    def test_config_staff_cannot_create_config_for_superuser(self, client, superuser, user):
        self._staff(client, "view_config", "add_config")
        form = {"content": "{}", "last_used_with_version": "1.0"}
        client.post("/admin/app/config/add/", {**form, "user": superuser.pk, "name": "planted"})
        assert not Config.objects.filter(name="planted").exists()
        # Positive control: the same form works for a regular user.
        client.post("/admin/app/config/add/", {**form, "user": user.pk, "name": "allowed"})
        assert Config.objects.filter(name="allowed", user=user).exists()

    def test_superuser_sees_every_config(self, admin_client, superuser, user):
        Config.objects.create(user=superuser, name="root-prod")
        Config.objects.create(user=user, name="alice-laptop")
        listing = admin_client.get("/admin/app/config/").content.decode()
        assert "root-prod" in listing and "alice-laptop" in listing
