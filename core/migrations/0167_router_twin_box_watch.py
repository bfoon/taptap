from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0166_app_usage_transport"),
    ]

    operations = [
        migrations.AddField(
            model_name="routertwin",
            name="copies_on",
            field=models.BooleanField(blank=True, null=True,
                                      help_text="What TapTap last told the standby: its copies of the main router's "
                                                "vouchers switched on (True) or off (False); None = never told"),
        ),
        migrations.AddField(
            model_name="routertwin",
            name="back_since",
            field=models.DateTimeField(blank=True, null=True,
                                       help_text="The box has answered again since then (it is handed back after a minute)"),
        ),
        migrations.AddField(
            model_name="routertwin",
            name="reflex_version",
            field=models.PositiveSmallIntegerField(default=0,
                                                   help_text="The standby's own watch script TapTap installed (0 = none)"),
        ),
    ]
