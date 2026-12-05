from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("origination", "0006_remove_loan_m3_loan_activation_shape_loan_closed_at_and_more"),
        ("settlement", "0005_attestation_paymentpart_reconciliationexception_and_more"),
    ]
    operations = [migrations.RunSQL(Path(__file__).with_name("m4_boundary.sql").read_text(encoding="utf-8"))]
