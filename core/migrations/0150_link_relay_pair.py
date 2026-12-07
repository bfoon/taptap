import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0149_easyhotspot_appliances"),
    ]

    operations = [
        migrations.CreateModel(
            name="LinkRelayPair",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("device", models.CharField(help_text="The box's name for the phone (phone-<id>)", max_length=64)),
                ("phone_port", models.PositiveIntegerField(unique=True)),
                ("box_port", models.PositiveIntegerField(unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("refreshed_at", models.DateTimeField(auto_now=True)),
                ("last_traffic_at", models.DateTimeField(blank=True, null=True)),
                ("bytes_to_box", models.BigIntegerField(default=0)),
                ("bytes_to_phone", models.BigIntegerField(default=0)),
                ("router", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="link_relay_pairs",
                                             to="core.router")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("router", "device"), name="one_relay_pair_per_phone")]},
        ),
    ]
