from pathlib import Path

import polib
from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Compile project PO catalogs on Windows without a system gettext install."

    def handle(self, *args, **options):
        for path in (Path(settings.BASE_DIR) / "locale").glob("*/LC_MESSAGES/django.po"):
            catalog = polib.pofile(str(path))
            if catalog.untranslated_entries():
                raise ValueError(f"Untranslated entries in {path}")
            catalog.save_as_mofile(str(path.with_suffix(".mo")))
            self.stdout.write(f"Compiled {path.parent.parent.name}")
