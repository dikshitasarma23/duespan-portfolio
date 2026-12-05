from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("ledger", "0002_posting_boundary")]
    operations = [migrations.RunSQL(
        """
        GRANT EXECUTE ON FUNCTION public.duespan_post_opening(uuid, uuid, uuid, date, bigint) TO duespan_migrator;
        REVOKE EXECUTE ON FUNCTION public.duespan_post_opening(uuid, uuid, uuid, date, bigint) FROM duespan_runtime;
        """,
        """
        GRANT EXECUTE ON FUNCTION public.duespan_post_opening(uuid, uuid, uuid, date, bigint) TO duespan_runtime;
        REVOKE EXECUTE ON FUNCTION public.duespan_post_opening(uuid, uuid, uuid, date, bigint) FROM duespan_migrator;
        """,
    )]
