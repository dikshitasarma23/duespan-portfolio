from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("origination", "0007_exception_audit")]

    operations = [
        migrations.CreateModel(
            name="LoginThrottle",
            fields=[
                ("key", models.CharField(max_length=80, primary_key=True, serialize=False)),
                ("window_start", models.DateTimeField(db_index=True)),
                ("attempts", models.PositiveSmallIntegerField()),
            ],
        ),
        migrations.RunSQL(
            "GRANT SELECT, INSERT, UPDATE ON public.origination_loginthrottle TO duespan_runtime",
            "REVOKE SELECT, INSERT, UPDATE ON public.origination_loginthrottle FROM duespan_runtime",
        ),
    ]
