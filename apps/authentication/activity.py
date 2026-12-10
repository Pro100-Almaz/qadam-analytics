from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from apps.authentication.models import CustomUser


def record_activity(user):
    now = timezone.now()
    cutoff = now - timedelta(minutes=5)
    if user.last_seen_at and user.last_seen_at > cutoff:
        return
    updated = CustomUser.objects.filter(pk=user.pk).filter(
        Q(last_seen_at__isnull=True) | Q(last_seen_at__lte=cutoff)
    ).update(last_seen_at=now)
    if updated:
        user.last_seen_at = now
