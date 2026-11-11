from django.db import migrations


def forward(apps, schema_editor):
    from apps.compliance import append_only

    append_only.install(schema_editor)


def reverse(apps, schema_editor):
    from apps.compliance import append_only

    append_only.install(schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [("compliance", "0001_initial")]
    operations = [migrations.RunPython(forward, reverse)]
