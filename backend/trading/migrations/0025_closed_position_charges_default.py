from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('trading', '0024_closed_position_charges_breakdown')]

    operations = [
        migrations.AlterField(
            model_name='closedpositionlog',
            name='charges_breakdown',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
