from datetime import date, datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError

from instruments.models import Instrument
from marketdata.calendar import MarketSessionCalendar
from marketdata.contracts import HistoryRequest, SOURCE_TIMEFRAMES
from marketdata.history import ensure_history


class Command(BaseCommand):
    help = "Recheck provider history for one instrument, timeframe and inclusive exchange-local date range."

    def add_arguments(self, parser):
        parser.add_argument("symbol")
        parser.add_argument("timeframe", choices=SOURCE_TIMEFRAMES)
        parser.add_argument("start", type=date.fromisoformat)
        parser.add_argument("end", type=date.fromisoformat)

    def handle(self, *args, **options):
        start, end = options["start"], options["end"]
        if end < start or end == date.max:
            raise CommandError("Provide a valid date range.")
        try:
            instrument = Instrument.objects.get(sym_ticker=options["symbol"].strip().upper())
            calendar = MarketSessionCalendar.for_instrument(instrument)
        except (Instrument.DoesNotExist, ValueError) as exc:
            raise CommandError(f"Unable to prepare history for {options['symbol']}.") from exc
        request = HistoryRequest(instrument, options["timeframe"], datetime.combine(start, time.min, calendar.zone),
                                 datetime.combine(end + timedelta(days=1), time.min, calendar.zone), calendar)
        result = ensure_history(request, refresh=True)
        if result.error:
            raise CommandError(result.error)
        self.stdout.write(f"Provider requests {result.requests}, candles returned {result.fetched}, rows changed {result.changed}.")
