"""Read every tracked repository of every organization again, so new releases show up.

    python manage.py rescan_repos

What the Rescan Repos button does for one organization. A repository that cannot be read is
logged and skipped. Safe to run again.
"""

from asgiref.sync import async_to_sync
from django.core.management.base import BaseCommand

from bridge.mutations.repo import rescan_all


class Command(BaseCommand):
    help = "Read every tracked repository again, so new releases show up"

    def handle(self, *args: object, **options: object) -> None:
        self.stdout.write(f"Read {async_to_sync(rescan_all)()} repositories")
