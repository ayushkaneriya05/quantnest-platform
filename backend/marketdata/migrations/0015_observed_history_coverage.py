from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("marketdata", "0014_marketdatacredential_and_more")]

    operations = [
        migrations.AddField(
            model_name="historycoverage", name="has_data", field=models.BooleanField(null=True),
        ),
        # The existing database default keeps old running workers compatible
        # during rollout and preserves their previously recorded diagnostics.
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.RemoveField(model_name="historycoverage", name="rejected_times")],
        ),
    ]
