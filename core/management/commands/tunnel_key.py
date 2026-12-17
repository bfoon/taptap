"""Make (or read) the TapTap Tunnel server's WireGuard key — no database needed.

The tunnel container runs this before anything else, so routers and EasyHotSpot boxes get their tunnel even while
the container still waits for the database. `python manage.py tunnel_key` also prints the public key by hand."""
from django.core.management.base import BaseCommand

from core.tunnel import WG_PUBLIC_FILE, ensure_server_identity


class Command(BaseCommand):
    help = "Create the TapTap Tunnel WireGuard server key if it is missing and print its public key."

    def handle(self, *args, **options):
        _, public_key = ensure_server_identity()
        self.stdout.write(f"TapTap Tunnel public key: {public_key} ({WG_PUBLIC_FILE})")
