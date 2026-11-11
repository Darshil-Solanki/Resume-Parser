"""Database-specific search structures (see apps/search/keyword.py):
Postgres gets GIN + trigram indexes, SQLite gets an FTS5 table. Other backends get nothing."""

from django.db import migrations


def forward(apps, schema_editor):
    from apps.search import keyword

    keyword.install(schema_editor)


def reverse(apps, schema_editor):
    from apps.search import keyword

    keyword.install(schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [("candidates", "0002_initial")]
    operations = [migrations.RunPython(forward, reverse)]
