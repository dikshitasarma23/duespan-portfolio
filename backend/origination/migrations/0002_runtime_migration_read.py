from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("origination", "0001_initial")]
    operations = [
        migrations.RunSQL(
            "GRANT SELECT ON public.django_migrations TO duespan_runtime",
            "REVOKE SELECT ON public.django_migrations FROM duespan_runtime",
        ),
    ]
