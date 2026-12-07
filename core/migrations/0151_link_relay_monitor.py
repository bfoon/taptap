from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0150_link_relay_pair"),
    ]

    operations = [
        migrations.AddField(
            model_name="linkrelaypair",
            name="phone_seen",
            field=models.CharField(blank=True, help_text="Address the phone last sent from", max_length=64),
        ),
        migrations.AddField(
            model_name="linkrelaypair",
            name="box_seen",
            field=models.CharField(blank=True, help_text="Address the box last sent from", max_length=64),
        ),
        migrations.AddField(
            model_name="linkrelaypair",
            name="dropped",
            field=models.BigIntegerField(default=0, help_text="Packets refused: not WireGuard, or over the speed limit"),
        ),
        migrations.CreateModel(
            name="LinkRelayStatus",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("ports", models.CharField(blank=True, max_length=20)),
                ("kbps", models.PositiveIntegerField(default=0)),
                ("pairs_open", models.PositiveIntegerField(default=0)),
                ("bind_errors", models.JSONField(blank=True, default=list)),
                ("bytes_total", models.BigIntegerField(default=0)),
                ("dropped_total", models.BigIntegerField(default=0)),
            ],
        ),
    ]
