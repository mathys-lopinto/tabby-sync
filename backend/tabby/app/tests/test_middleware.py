import pytest


@pytest.mark.django_db
class TestTokenMiddleware:
    def test_no_token_no_auth(self, api_client):
        r = api_client.get("/api/1/configs")
        assert r.status_code == 403

    def test_invalid_bearer_token(self, api_client):
        api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-real-token")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 403

    def test_valid_bearer_token(self, user, api_client):
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {user._just_generated_token}")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 200

    def test_query_param_token(self, user, api_client):
        r = api_client.get(f"/api/1/configs?auth_token={user._just_generated_token}")
        assert r.status_code == 200

    def test_malformed_authorization_header(self, api_client):
        api_client.credentials(HTTP_AUTHORIZATION="Malformed")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 403

    def test_non_bearer_scheme_ignored(self, user, api_client):
        api_client.credentials(HTTP_AUTHORIZATION=f"Basic {user._just_generated_token}")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 403

    def test_empty_bearer_value(self, api_client):
        api_client.credentials(HTTP_AUTHORIZATION="Bearer ")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 403

    def test_empty_query_param(self, api_client):
        r = api_client.get("/api/1/configs?auth_token=")
        assert r.status_code == 403

    def test_inactive_user_is_rejected(self, user, api_client):
        # Django's ModelBackend.user_can_authenticate returns False when
        # is_active is False, so login() refuses to set the session.
        user.is_active = False
        user.save()
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {user._just_generated_token}")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 403

    def test_query_param_takes_precedence_over_header(self, user, other_user, api_client):
        # The query param is read first. Kept as is in v1 for compatibility.
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {other_user._just_generated_token}")
        r = api_client.get(f"/api/1/user?auth_token={user._just_generated_token}")
        assert r.status_code == 200
        assert r.json()["username"] == user.username

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"HTTP_AUTHORIZATION": "Bearer caf\u00e9"},
            {"QUERY_STRING": "auth_token=%C3%A9"},
        ],
    )
    def test_non_ascii_token_is_rejected_without_error(self, api_client, kwargs):
        r = api_client.get("/api/1/configs", **kwargs)
        assert r.status_code == 403


@pytest.mark.django_db
class TestTokenMiddlewareScope:
    """A sync token must only authenticate /api/ requests, never /admin/."""

    @pytest.fixture
    def staff_user(self, db):
        from tabby.app.models import User

        return User.objects.create_superuser(username="boss", password="s3cret!")

    def test_bearer_token_does_not_open_admin(self, staff_user, client):
        token = staff_user._just_generated_token
        r = client.get("/admin/", HTTP_AUTHORIZATION=f"Bearer {token}")
        assert r.status_code == 302
        assert r["Location"].startswith("/admin/login/")

    def test_query_param_token_does_not_open_admin(self, staff_user, client):
        r = client.get(f"/admin/?auth_token={staff_user._just_generated_token}")
        assert r.status_code == 302
        assert r["Location"].startswith("/admin/login/")

    def test_bearer_token_cannot_post_to_admin(self, staff_user, user, client):
        old_hash = user.config_sync_token_hash
        r = client.post(
            f"/admin/app/user/{user.pk}/regenerate-token/",
            HTTP_AUTHORIZATION=f"Bearer {staff_user._just_generated_token}",
        )
        assert r.status_code == 302
        assert r["Location"].startswith("/admin/login/")
        user.refresh_from_db()
        assert user.config_sync_token_hash == old_hash

    def test_staff_token_still_works_on_api(self, staff_user, api_client):
        api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {staff_user._just_generated_token}")
        r = api_client.get("/api/1/configs")
        assert r.status_code == 200
