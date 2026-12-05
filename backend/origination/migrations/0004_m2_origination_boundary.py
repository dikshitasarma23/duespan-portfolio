from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("origination", "0003_m2_origination"),
        ("ledger", "0002_posting_boundary"),
    ]
    operations = [
        migrations.RunSQL(Path(__file__).with_name("m2_boundary.sql").read_text(encoding="utf-8")),
    ]
