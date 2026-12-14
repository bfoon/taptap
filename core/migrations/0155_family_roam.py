# Home + Roam family plans (core/family_roam.py). Written by hand: the three pending
# memberpaymentintent/memberportalevent field changes are left out, as in 0154.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0154_member_wifi_lock"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PlanRoamRule",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("enabled", models.BooleanField(default=True)),
                ("roam_mb", models.PositiveIntegerField(default=1024, help_text="MB the family may use away from home in each period")),
                ("period", models.CharField(choices=[("plan", "Each paid period"), ("month", "Calendar month"),
                                                     ("week", "Week (Monday to Sunday)"), ("day", "Day")],
                                            default="plan", max_length=8)),
                ("home_share", models.PositiveSmallIntegerField(
                    default=50, help_text="% of the plan's devices that keep working at home once the roaming data is used up")),
                ("away_at_once", models.PositiveSmallIntegerField(
                    default=0, help_text="Devices online away from home at the same time (0 = no limit)")),
                ("warn_at", models.PositiveSmallIntegerField(default=80, help_text="% of the roaming data at which the member is told")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("plan", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="roam_rule",
                                              to="core.memberplan")),
                ("updated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                                 related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="MemberRoamUsage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("period_key", models.CharField(max_length=24)),
                ("period_start", models.DateTimeField()),
                ("away_bytes", models.BigIntegerField(default=0)),
                ("home_bytes", models.BigIntegerField(default=0)),
                ("topup_mb", models.PositiveIntegerField(default=0)),
                ("used_up_at", models.DateTimeField(blank=True, null=True)),
                ("warned_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="+", to="core.business")),
                ("member", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="roam_usage",
                                             to="core.voucher")),
            ],
            options={"ordering": ["-period_start"]},
        ),
        migrations.AddConstraint(
            model_name="memberroamusage",
            constraint=models.UniqueConstraint(fields=("member", "period_key"), name="member_roam_usage_once"),
        ),
        migrations.CreateModel(
            name="MemberRoamSetting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("home_slots", models.JSONField(blank=True, default=list)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("member", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="roam_setting",
                                                to="core.voucher")),
                ("updated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                                 related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
