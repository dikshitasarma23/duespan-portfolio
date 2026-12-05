from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("ledger", "0001_initial")]
    operations = [
        migrations.RunSQL(Path(__file__).with_name("posting_boundary.sql").read_text(encoding="utf-8")),
    ]
