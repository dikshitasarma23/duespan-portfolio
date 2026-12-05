from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models.functions import Now

from origination.models import LoginThrottle


class Command(BaseCommand):
    help = "Remove login throttle counters untouched for at least 24 hours."

    def handle(self, *args, **options):
        removed, _ = LoginThrottle.objects.filter(window_start__lt=Now() - timedelta(days=1)).delete()
        self.stdout.write(f"Expired login counters removed: {removed}")
