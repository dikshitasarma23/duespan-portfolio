from django.core.management.base import BaseCommand
from django.utils import timezone

from origination.commands import materialize_expired
from origination.models import Application


class Command(BaseCommand):
    help = "Record expiry of current M2 offers. Borrower acceptance also checks the deadline independently."

    def handle(self, *args, **options):
        ids = Application.objects.filter(
            state=Application.State.OFFERED, current_offer__expires_at__lte=timezone.now(),
        ).order_by("id").values_list("id", flat=True).iterator()
        count = sum(materialize_expired(application_id) for application_id in ids)
        self.stdout.write(f"Expired offers recorded: {count}")
