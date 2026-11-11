"""Postgres Row-Level Security policies. A no-op on SQLite, which has no RLS: there,
tenant isolation relies on the application-level TenantManager alone (ADR-0007)."""

from django.db import migrations

from apps.core.rls import POLICY, RLS_TABLES


def forward_sql() -> str:
    return "\n".join(
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY; ALTER TABLE {t} FORCE ROW LEVEL SECURITY; "
        f"CREATE POLICY tenant_isolation ON {t} USING ({POLICY}) WITH CHECK ({POLICY});"
        for t in RLS_TABLES)


def reverse_sql() -> str:
    return "\n".join(f"DROP POLICY IF EXISTS tenant_isolation ON {t}; "
                     f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY; "
                     f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY;" for t in RLS_TABLES)


def forward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(forward_sql(), params=None)


def reverse(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(reverse_sql(), params=None)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0001_initial"),
        ("candidates", "0002_initial"),
        ("documents", "0001_initial"),
        ("parsing", "0001_initial"),
        ("matching", "0001_initial"),
    ]
    operations = [migrations.RunPython(forward, reverse)]
