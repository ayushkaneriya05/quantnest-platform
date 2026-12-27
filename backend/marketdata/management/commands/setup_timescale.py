"""Configure TimescaleDB hypertable, compression, partial index, and continuous aggregates."""
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction
from psycopg2 import sql

_CONTINUOUS_AGGREGATES = (
    ("marketdata_candle_5m", "5 minutes", "30 days", "1 minute", "5 minutes"),
    ("marketdata_candle_15m", "15 minutes", "60 days", "5 minutes", "15 minutes"),
    ("marketdata_candle_1h", "1 hour", "180 days", "15 minutes", "1 hour"),
)


class Command(BaseCommand):
    help = "Convert candles to a Timescale hypertable and configure compression and continuous aggregates."

    def handle(self, *args, **options):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE")
                cursor.execute(
                    "SELECT 1 FROM _timescaledb_catalog.hypertable "
                    "WHERE schema_name = 'public' AND table_name = 'marketdata_candle'"
                )
                is_hypertable = cursor.fetchone() is not None
                cursor.execute(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'marketdata_candle'::regclass AND contype = 'p'"
                )
                target_pk = 'PRIMARY KEY (id, "time", provider, symbol, timeframe)'
                if cursor.fetchone() != (target_pk,):
                    # Include provider in PK and compress_segmentby so multi-provider inserts
                    # never decompress unrelated markets or providers during conflict checks.
                    cursor.execute(
                        "ALTER TABLE marketdata_candle DROP CONSTRAINT IF EXISTS marketdata_candle_pkey, "
                        f"ADD {target_pk}"
                    )
                if not is_hypertable:
                    cursor.execute(
                        "SELECT create_hypertable('marketdata_candle', 'time', "
                        "chunk_time_interval => INTERVAL '7 days', "
                        "if_not_exists => TRUE, migrate_data => TRUE)"
                    )
                else:
                    cursor.execute("SELECT set_chunk_time_interval('marketdata_candle', INTERVAL '7 days')")
                cursor.execute(
                    "ALTER TABLE marketdata_candle SET (timescaledb.compress, "
                    "timescaledb.compress_segmentby = 'provider,symbol,timeframe', "
                    "timescaledb.compress_orderby = 'time DESC')"
                )
                cursor.execute(
                    "SELECT add_compression_policy('marketdata_candle', INTERVAL '7 days', if_not_exists => TRUE)"
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS marketdata_candle_confirmed_idx "
                    'ON marketdata_candle (provider, symbol, timeframe, "time" DESC) '
                    "WHERE provider_confirmed = TRUE"
                )

            # Continuous aggregates cannot be created inside an explicit transaction block in TimescaleDB.
            with connection.cursor() as cursor:
                for view_name, bucket, start_offset, end_offset, schedule_interval in _CONTINUOUS_AGGREGATES:
                    cursor.execute(
                        sql.SQL("""
                        CREATE MATERIALIZED VIEW IF NOT EXISTS {view_name}
                        WITH (timescaledb.continuous) AS
                        SELECT
                            time_bucket({bucket}, "time") AS bucket,
                            provider,
                            symbol,
                            first(open, "time") AS open,
                            max(high) AS high,
                            min(low) AS low,
                            last(close, "time") AS close,
                            sum(volume) AS volume
                        FROM marketdata_candle
                        WHERE timeframe = '1m' AND provider_confirmed = TRUE
                        GROUP BY bucket, provider, symbol
                        WITH NO DATA
                        """).format(view_name=sql.Identifier(view_name), bucket=sql.Literal(bucket))
                    )
                    cursor.execute(
                        """
                        SELECT add_continuous_aggregate_policy(%s::regclass,
                            start_offset => %s::interval,
                            end_offset => %s::interval,
                            schedule_interval => %s::interval,
                            if_not_exists => TRUE)
                        """,
                        [view_name, start_offset, end_offset, schedule_interval],
                    )
        except DatabaseError as error:
            raise CommandError(
                "Timescale setup failed. Review database permissions/schema and the reported cause."
            ) from error
        self.stdout.write(
            self.style.SUCCESS("Candle hypertable, compression, partial index, and continuous aggregates configured.")
        )
