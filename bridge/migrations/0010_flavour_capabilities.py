from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bridge", "0009_backend_instance_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="flavour",
            name="capabilities",
            field=models.JSONField(
                blank=True,
                help_text="What it must be granted where it runs (arkitekt-spec's capabilities); null when its release could not say.",
                null=True,
            ),
        ),
    ]
