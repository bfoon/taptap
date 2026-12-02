"""Row locks that would fail on PostgreSQL, found in the code itself — so the SQLite test run catches them too.

``select_for_update()`` with ``select_related()`` through a nullable foreign key makes a LEFT OUTER JOIN, and
PostgreSQL refuses ``FOR UPDATE`` on that ("cannot be applied to the nullable side of an outer join"); SQLite
ignores row locks, so the tests passed while the live server answered 500. Lock only the row itself:
``select_for_update(of=('self',))``.
"""
import re
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase

CORE = Path(settings.BASE_DIR) / 'core'
LOCK_THEN_JOIN = re.compile(r"(\w+)\.objects\s*\.select_for_update\(([^)]*)\)\s*\.select_related\(([^)]*)\)")
JOIN_THEN_LOCK = re.compile(r"(\w+)\.objects\s*\.select_related\(([^)]*)\)\s*\.select_for_update\(([^)]*)\)")


def _nullable(model, path):
    for part in path.split('__'):
        f = model._meta.get_field(part)
        if f.null:
            return True
        model = f.related_model
    return False


class PostgresRowLocks(SimpleTestCase):
    def test_no_lock_through_a_nullable_join(self):
        models = {m.__name__: m for cfg in apps.get_app_configs() for m in cfg.get_models()}
        bad, seen = [], 0
        for path in sorted(CORE.rglob('*.py')):
            if 'tests' in path.parts or 'migrations' in path.parts:
                continue
            src = path.read_text()
            hits = [(m.group(1), m.group(2), m.group(3), m.start()) for m in LOCK_THEN_JOIN.finditer(src)]
            hits += [(m.group(1), m.group(3), m.group(2), m.start()) for m in JOIN_THEN_LOCK.finditer(src)]
            for name, lock_args, related, at in hits:
                model = models.get(name)
                if model is None or 'of=' in lock_args:
                    continue
                seen += 1
                joins = [r for r in re.findall(r"""['"]([\w]+)['"]""", related) if _nullable(model, r)]
                if joins:
                    bad.append(f'{path.relative_to(CORE.parent)}:{src.count(chr(10), 0, at) + 1} {name} via {joins}')
        self.assertGreater(seen, 5, 'the scan found no row locks — the pattern needs updating')
        self.assertEqual(bad, [], "select_for_update() through a nullable join fails on PostgreSQL — use of=('self',):\n" + '\n'.join(bad))
