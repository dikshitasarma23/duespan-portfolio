import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("origination", "0006_remove_loan_m3_loan_activation_shape_loan_closed_at_and_more")]
    operations = [
        migrations.AlterField(
            model_name="auditevent",
            name="application",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="audit_events", to="origination.application"),
        ),
        migrations.AddConstraint(
            model_name="auditevent",
            constraint=models.CheckConstraint(
                condition=models.Q(application__isnull=False) | models.Q(references__has_key="exception_id"),
                name="audit_requires_case_or_exception",
            ),
        ),
    ]
