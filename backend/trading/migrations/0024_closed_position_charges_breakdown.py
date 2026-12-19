from django.db import migrations, models
from django.db.models import Count, Exists, F, OuterRef, Subquery
from django.db.models.functions import JSONObject


def copy_recorded_breakdowns(apps, schema_editor):
    close = apps.get_model('trading', 'ClosedPositionLog')
    fill = apps.get_model('trading', 'TradeHistory')
    alias = schema_editor.connection.alias
    closes = close.objects.using(alias)

    # The old close rows have no fill foreign key. Only copy when the
    # recorded facts identify exactly one close and one matching fill.
    identity = {
        field: OuterRef(field) for field in (
            'account_id', 'instrument_id', 'exit_time', 'exit_price', 'side',
            'quantity', 'recorded_charges',
        )
    }
    duplicate_close = closes.filter(**identity).exclude(pk=OuterRef('pk'))
    candidates = fill.objects.using(alias).filter(
        order__account_id=OuterRef('account_id'),
        order__instrument_id=OuterRef('instrument_id'),
        timestamp=OuterRef('exit_time'),
        executed_price=OuterRef('exit_price'),
        quantity=OuterRef('quantity'),
        charges=OuterRef('recorded_charges'),
    ).order_by()
    unitemized = closes.filter(recorded_charges__gt=0, charges_breakdown={})
    unitemized.filter(exit_reason='official_settlement').update(charges_breakdown=JSONObject(
        settlement_charges=F('recorded_charges'), total_charges=F('recorded_charges'),
    ))
    for position_side, closing_side in (('LONG', 'SELL'), ('SHORT', 'BUY')):
        matching = candidates.filter(order__transaction_type=closing_side)
        counts = matching.values('order__instrument_id').annotate(matches=Count('pk')).filter(matches=1)
        unitemized.filter(side=position_side).exclude(exit_reason='official_settlement').filter(
            ~Exists(duplicate_close), Exists(counts),
        ).update(charges_breakdown=Subquery(matching.values('charges_breakdown')[:1]))


class Migration(migrations.Migration):
    dependencies = [('trading', '0023_execution_times')]

    operations = [
        migrations.AddField(
            model_name='closedpositionlog',
            name='charges_breakdown',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(copy_recorded_breakdowns, migrations.RunPython.noop),
    ]
