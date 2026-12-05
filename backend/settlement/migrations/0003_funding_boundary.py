from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("settlement", "0002_m3_boundary")]
    operations = [migrations.RunSQL(Path(__file__).with_name("funding_boundary.sql").read_text(encoding="utf-8"))]
