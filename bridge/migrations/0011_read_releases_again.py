from django.db import migrations


def forget_seen(apps, schema_editor):
    """Releases read before capabilities were stored lost them: the next scan reads all again."""
    apps.get_model("bridge", "OciRepo").objects.update(seen={})


class Migration(migrations.Migration):
    dependencies = [
        ("bridge", "0010_flavour_capabilities"),
    ]

    operations = [migrations.RunPython(forget_seen, migrations.RunPython.noop)]
