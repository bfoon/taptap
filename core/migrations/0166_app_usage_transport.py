from django.db import migrations, models


def _f(text):
    return models.BigIntegerField(default=0, help_text=text)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0165_plan_swaps"),
    ]

    operations = [
        migrations.AddField(model_name="appusage", name="plain",
                            field=_f("Bytes over plain web (TCP 80): what a cache, such as an EasyHotSpot box, can keep")),
        migrations.AddField(model_name="appusage", name="secure",
                            field=_f("Bytes over secure web (TCP 443): no cache can keep them")),
        migrations.AddField(model_name="appusage", name="quic",
                            field=_f("Bytes over QUIC (UDP 443): no cache can keep them")),
        migrations.AddField(model_name="deviceappusage", name="plain", field=_f("Bytes over plain web (TCP 80)")),
        migrations.AddField(model_name="deviceappusage", name="secure", field=_f("Bytes over secure web (TCP 443)")),
        migrations.AddField(model_name="deviceappusage", name="quic", field=_f("Bytes over QUIC (UDP 443)")),
    ]
