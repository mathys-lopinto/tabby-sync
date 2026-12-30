from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotAuthenticated, PermissionDenied
from rest_framework.mixins import RetrieveModelMixin, UpdateModelMixin
from rest_framework.viewsets import GenericViewSet

from ..models import Config, User


class ScopedActiveConfig(serializers.PrimaryKeyRelatedField):
    """Restrict assignable configs to the requesting user's own."""

    def get_queryset(self):
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return Config.objects.none()
        return Config.objects.filter(user=request.user)


class UserSerializer(serializers.ModelSerializer):
    active_config = ScopedActiveConfig(allow_null=True, required=False)
    # Backwards-compat placeholder. The real token is hashed at rest and
    # never sent to the client. Older Tabby desktop builds may still read
    # this field; returning null avoids a KeyError on their side without
    # leaking anything.
    config_sync_token = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "active_config",
            "active_version",
            "config_sync_token",
        )
        read_only_fields = ("id", "username", "config_sync_token")

    def get_config_sync_token(self, obj):
        return None

    def update(self, instance, validated_data):
        # Write only the fields the client may change, and only while the
        # account is still active with the same token. A plain save() would
        # write back the whole row as loaded at the start of the request,
        # undoing a token rotation, deactivation or deletion made meanwhile.
        changes = {**validated_data, "modified_at": timezone.now()}
        updated = User.objects.filter(
            pk=instance.pk,
            is_active=True,
            config_sync_token_hash=instance.config_sync_token_hash,
        ).update(**changes)
        if not updated:
            raise NotAuthenticated()
        for field, value in changes.items():
            setattr(instance, field, value)
        return instance


class UserViewSet(RetrieveModelMixin, UpdateModelMixin, GenericViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer

    def get_object(self):
        if self.request.user.is_authenticated:
            return self.request.user
        raise PermissionDenied()
