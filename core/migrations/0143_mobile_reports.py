import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0142_free_drops"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MobileReport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("crash", "App crashed"), ("native", "Crashed in native code"), ("anr", "Froze (not responding)"), ("killed", "Closed by the phone"), ("call_lost", "Closed during a call"), ("error", "Error in the app"), ("call", "Call")], db_index=True, max_length=12)),
                ("title", models.CharField(max_length=200)),
                ("detail", models.TextField(blank=True)),
                ("data", models.JSONField(blank=True, default=dict)),
                ("fingerprint", models.CharField(db_index=True, max_length=40)),
                ("client_id", models.CharField(blank=True, max_length=40)),
                ("app_version", models.CharField(blank=True, max_length=20)),
                ("platform", models.CharField(blank=True, max_length=10)),
                ("device_name", models.CharField(blank=True, max_length=80)),
                ("os", models.CharField(blank=True, max_length=60)),
                ("happened_at", models.DateTimeField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("business", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="core.business")),
                ("device", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="reports", to="core.mobiledevice")),
                ("user", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-happened_at"], "indexes": [models.Index(fields=["kind", "happened_at"], name="mobrep_kind_time_idx")]},
        ),
    ]
