from django.db import migrations


def seed(apps, schema_editor):
    # Use the live service (the seed is plain data; models used are stable).
    from apps.taxonomy.services import load_seed

    load_seed()


class Migration(migrations.Migration):
    dependencies = [("taxonomy", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
