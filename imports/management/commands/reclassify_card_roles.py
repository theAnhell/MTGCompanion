from django.core.management.base import BaseCommand

from cards.services import reclassify_card_roles


class Command(BaseCommand):
    help = "Recompute Card.roles (ramp/draw/removal/land) from stored oracle text, without re-syncing Scryfall."

    def handle(self, *args, **options):
        count = reclassify_card_roles()
        self.stdout.write(self.style.SUCCESS(f"Updated roles on {count} cards."))
