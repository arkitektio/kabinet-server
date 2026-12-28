from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bridge", "0008_contract_hash"),
    ]

    operations = [
        migrations.AddField(
            model_name="backend",
            name="instance_id",
            field=models.CharField(
                blank=True,
                help_text="What tells this installation of the deployer from others on its device",
                max_length=1000,
                null=True,
            ),
        ),
    ]
