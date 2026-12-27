"""FYERS market-data API and SDK adapters; consumers receive QuantNest data."""
import logging
import re
import socket
import ssl
import threading
import time
from datetime import UTC, date, datetime, timedelta

import requests
from common.enums import ChartTimeframe, InstrumentType
from django.conf import settings
from fyers_apiv3.FyersWebsocket import data_ws
from websocket import WebSocketException

from .contracts import HistoryRequest, ProviderError, normalize_symbol
from .interfaces import BaseMarketDataProvider, ProviderCapabilities
from .live_feed import MarketObservationClient
from .models import MarketDataToken
from .registry import register_market_data_provider

logger = logging.getLogger(__name__)


@register_market_data_provider("fyers")
class FyersProvider(BaseMarketDataProvider):
    name = "fyers"
    display_name = "FYERS Market Data"
    capabilities = ProviderCapabilities(
        max_ws_subscriptions=5000,
        request_interval_ms=120,
        daily_request_limit=500_000,
        quota_timezone="Asia/Kolkata",
    )
    DATA_URL = "https://api-t1.fyers.in/data"
    EXPIRED_HISTORY_ENDPOINT = "history/fno/expired/historical-data"
    EXPIRY_DATES_ENDPOINT = "history/fno/expired/expiry-dates"
    EXPIRED_CONTRACTS_ENDPOINT = "history/fno/expired/underlying-symbols"
    RESOLUTIONS = {"1m": "1", "1D": "D"}
    MONTH_NAMES = ('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC')
    history_window_days = {"1m": 30, "1D": 360}
    quote_batch_size = 50  # FYERS' GET quotes endpoint limit.

    def __init__(self):
        self._transport = threading.local()

    @property
    def account_key(self):
        return settings.FYERS_CLIENT_ID

    def _get(self, endpoint: str, parameters: dict) -> dict:
        """Bound read-only HTTP waits and retain errors the SDK masks as -99.

        History preparation already schedules retries. Do not multiply calls
        here when the network is down, and never log credentials or headers.
        """
        from .providers import acquire_data_request
        access_token = MarketDataToken.active_access_token()
        if not access_token:
            raise ProviderError("Authorize the market-data connection before fetching FYERS data.")
        acquire_data_request(self)
        if not hasattr(self._transport, 'session'):
            self._transport.session = requests.Session()
        try:
            response = self._transport.session.get(f"{self.DATA_URL}/{endpoint}", params=parameters,
                headers={"Authorization": f"{settings.FYERS_CLIENT_ID}:{access_token}", "version": "3"},
                timeout=(5, 15))
        except requests.RequestException as exc:
            kind = type(exc).__name__
            logger.warning("FYERS data transport failed endpoint=%s category=%s", endpoint, kind)
            raise ProviderError(f"FYERS data connection failed ({kind}). Check network/DNS/TLS connectivity and retry.",
                retryable=isinstance(exc, (requests.ConnectionError, requests.Timeout))) from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"FYERS data returned an unreadable response (HTTP {response.status_code}); retry shortly.") from exc
        if not isinstance(payload, dict):
            raise ProviderError("FYERS data returned an invalid response; retry shortly.")
        if response.status_code == 429:
            retry_after_raw = response.headers.get("Retry-After", "")
            try:
                retry_s = min(max(float(retry_after_raw), 1.0), 10.0)
            except ValueError:
                retry_s = 2.0
            logger.warning("FYERS data rate-limited (HTTP 429) endpoint=%s retry_after=%.1fs", endpoint, retry_s)
            time.sleep(retry_s)
            raise ProviderError("FYERS data rate limit reached; retry shortly.", retryable=True)
        if response.status_code in (401, 403) or payload.get("code") in (-8, -15, -16, -17):
            MarketDataToken.objects.filter(pk=1, is_active=True).update(is_active=False)
            raise ProviderError("FYERS data authorization failed. Check the source account's access and reauthorize market data.")
        if not response.ok:
            raise ProviderError(f"FYERS data request failed (HTTP {response.status_code}): {payload.get('message') or 'Provider unavailable.'}",
                retryable=response.status_code in (502, 503, 504))
        return payload

    def live_client(self):
        return FyersLiveFeedClient()

    def _discovery_data(self, endpoint, parameters):
        """Only documented successful discovery responses can establish a list.

        FYERS returns a short underlying name in data.symbol (for example SBIN),
        not the exchange-qualified request symbol. Retain both as provenance;
        never invent a mapping by stripping guessed symbol suffixes.
        """
        response = self._get(endpoint, parameters)
        if response.get('s') != 'ok':
            raise ProviderError(f"FYERS contract discovery failed (code {response.get('code')}): {response.get('message') or 'No reason supplied.'}")
        data = response.get('data')
        if not isinstance(data, dict) or not isinstance(data.get('symbol'), str) or not data['symbol'].strip():
            raise ProviderError('FYERS returned malformed contract discovery data.')
        return data

    def expiry_dates(self, symbol: str, start: date, end: date) -> dict:
        """Discover actual expiries in one inclusive range of at most 366 days."""
        if not 0 <= (end - start).days < 366:
            raise ValueError('Choose an increasing expiry range of at most 366 days.')
        symbol = normalize_symbol(symbol)
        data = self._discovery_data(self.EXPIRY_DATES_ENDPOINT, {
            'symbol': symbol, 'range_from': start.isoformat(), 'range_to': end.isoformat(), 'date_format': '1'})
        try:
            if data['from_date'] != start.isoformat() or data['to_date'] != end.isoformat():
                raise ValueError('Range mismatch')
            expiries = {}
            for kind, field in ((InstrumentType.FUTURE, 'futures'), (InstrumentType.OPTION, 'options')):
                values = data['expiry_dates'][field]
                if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                    raise ValueError('Expected dates')
                dates = [date.fromisoformat(value) for value in values]
                if (any(value.isoformat() != text for value, text in zip(dates, values, strict=True)) or
                        any(not start <= value <= end for value in dates)):
                    raise ValueError('Outside range')
                expiries[kind] = sorted(set(dates))
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError('FYERS returned invalid expiry dates or a different requested range.') from exc
        return {'underlying': symbol, 'provider_underlying': data['symbol'], 'expiries': expiries}

    def expired_contracts(self, symbol: str, expiry: date) -> dict:
        """Discover exact symbols only; this endpoint does not establish lot terms."""
        symbol = normalize_symbol(symbol)
        data = self._discovery_data(self.EXPIRED_CONTRACTS_ENDPOINT,
                                    {'symbol': symbol, 'expiry_date': expiry.isoformat()})
        try:
            if data['expiry_date'] != expiry.isoformat():
                raise ValueError('Expiry mismatch')
            contracts, seen = {}, set()
            for kind, field in ((InstrumentType.FUTURE, 'futures'), (InstrumentType.OPTION, 'options')):
                values = data['contracts'][field]
                if not isinstance(values, list):
                    raise ValueError('Expected symbols')
                unique = []
                for value in values:
                    if (not isinstance(value, str) or normalize_symbol(value) != value or
                            value.split(':')[0] != symbol.split(':')[0]):
                        raise ValueError('Invalid or foreign-exchange symbol')
                    if value in seen:
                        continue  # FYERS can repeat identical symbols in an expired list.
                    seen.add(value)
                    unique.append(value)
                contracts[kind] = unique
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError('FYERS returned invalid expired-contract symbols or a different expiry.') from exc
        return {'underlying': symbol, 'provider_underlying': data['symbol'], 'expiry': expiry, 'contracts': contracts}

    @staticmethod
    def expired_contract_terms(listing: dict) -> list[dict]:
        """Read strike/right from exact discovered symbols, never invent a ticker.

        FYERS monthly names use YYMMM; weekly names use YYMDD (OND for Oct-Dec).
        The discovery response supplies the underlying and actual expiry, so no
        expiry-calendar guessing or first-number extraction is necessary.
        """
        from decimal import Decimal
        expiry = listing['expiry']
        root = re.escape(listing['underlying'].split(':')[0] + ':' + listing['provider_underlying'])
        monthly = f'{expiry:%y}{FyersProvider.MONTH_NAMES[expiry.month-1]}'
        weekly = f'{expiry:%y}{"123456789OND"[expiry.month-1]}{expiry.day:02}'
        prefixes = f'(?:{monthly}|{weekly})'
        result = []
        for kind, symbols in listing['contracts'].items():
            suffix = r'(?P<strike>\d+(?:\.\d+)?)(?P<right>CE|PE)' if kind == InstrumentType.OPTION else 'FUT'
            pattern = re.compile(root + prefixes + suffix)
            for symbol in symbols:
                match = pattern.fullmatch(symbol)
                if match is None:
                    raise ProviderError(f'Unsupported FYERS expired-contract format: {symbol}.')
                result.append({'sym_ticker': symbol, 'expiry_date': expiry, 'instrument_type': kind,
                    'strike_price': Decimal(match['strike']) if kind == InstrumentType.OPTION else None,
                    'option_type': match['right'] if kind == InstrumentType.OPTION else 'XX'})
        return result

    def quotes(self, symbols: list[str]) -> dict[str, dict]:
        """Acquire watchlist snapshots together; one bad symbol does not hide others."""
        symbols = list(dict.fromkeys(normalize_symbol(symbol) for symbol in symbols))
        quotes = {}
        for start in range(0, len(symbols), self.quote_batch_size):
            batch = symbols[start:start + self.quote_batch_size]
            try:
                requested_at = datetime.now(UTC).isoformat()
                response = self._get("quotes", {"symbols": ",".join(batch)})
                if response["s"] != "ok":
                    raise ValueError(response["message"])
                for row in response["d"]:
                    if row["s"] != "ok" or row["n"] not in batch:
                        continue
                    values = row["v"]
                    quotes[row["n"]] = {
                        "symbol": row["n"], "price": values["lp"],
                        "timestamp": datetime.fromtimestamp(int(values["tt"]), UTC).isoformat(),
                        # A live tick received during this request must stay newer.
                        "change_percent": values["chp"], "updated_at": requested_at,
                        "source": "provider",
                    }
            except ProviderError:
                break
            except Exception:
                logger.exception("FYERS quotes failed symbols=%s", batch)
        return quotes

    def history(self, window: HistoryRequest):
        symbol, timeframe = window.instrument.sym_ticker, window.timeframe
        start_dt, end_dt = window.start, window.end - timedelta(seconds=1)
        expired = (window.instrument.instrument_type in (InstrumentType.FUTURE, InstrumentType.OPTION)
                   and window.instrument.expiry_date is not None
                   and window.instrument.expiry_date < datetime.now(window.calendar.zone).date())
        request: dict[str, str | int] = {
            "symbol": normalize_symbol(symbol),
            "resolution": self.RESOLUTIONS[timeframe], "date_format": "0",
            "range_from": str(int(start_dt.timestamp())), "range_to": str(int(end_dt.timestamp())),
            # Every stored series belongs to this exact contract, not a roll.
            "cont_flag": "0",
        }
        endpoint = "history"
        if expired:
            # Archived contracts use FYERS' distinct endpoint. Keep transport,
            # quotas and canonical candle validation shared with active history.
            endpoint = self.EXPIRED_HISTORY_ENDPOINT
            request.pop('cont_flag')
            request.update(resolution="1D" if timeframe == ChartTimeframe.D1 else self.RESOLUTIONS[timeframe],
                           include_oi=0, include_greeks=0)
        try:
            response = self._get(endpoint, request)
            if response["s"] not in ("ok", "no_data"):
                logger.error("FYERS history rejected symbol=%s timeframe=%s from=%s to=%s status=%s code=%s message=%s",
                             request["symbol"], timeframe, start_dt.isoformat(), end_dt.isoformat(),
                             response["s"], response.get("code"), response.get("message"))
                raise ProviderError(f"FYERS rejected historical data (code {response.get('code')}): {response.get('message') or 'No reason supplied.'}")
            rows = response.get('candles', []) if response['s'] == 'no_data' else response['candles']
            if expired:
                columns = response.get('columns', [])
                required = ('timestamp', 'open', 'high', 'low', 'close', 'volume')
                if (response.get('schema_version') != 1 or response.get('symbol') != request['symbol']
                        or response.get('resolution') != request['resolution']
                        or not isinstance(columns, list) or not all(isinstance(name, str) for name in columns)
                        or len(columns) != len(set(columns)) or not set(required).issubset(columns)):
                    raise ProviderError('FYERS returned an unsupported expired-contract candle schema or identity.')
                indexes = [columns.index(name) for name in required]
                if (not isinstance(response.get('candles'), list)
                        or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)
                        or response['s'] == 'no_data' and rows):
                    raise ProviderError('FYERS returned a malformed expired-contract candle.')
                # Optional provider columns never shift prices/volume. OI and
                # Greeks are not requested until a consumer needs them.
                rows = [[row[index] for index in indexes] for row in rows]
            if response['s'] == 'no_data':
                logger.debug("FYERS history empty symbol=%s timeframe=%s from=%s to=%s",
                             request["symbol"], timeframe, start_dt.isoformat(), end_dt.isoformat())
                return []
            return [{"time": datetime.fromtimestamp(row[0], UTC),
                     "open": row[1], "high": row[2], "low": row[3], "close": row[4], "volume": row[5]}
                    for row in rows]
        except ProviderError:
            raise
        except Exception as exc:
            logger.exception("FYERS history failed symbol=%s timeframe=%s from=%s to=%s",
                             request["symbol"], timeframe, start_dt.isoformat(), end_dt.isoformat())
            raise ProviderError("FYERS history is unavailable. Check the market-data connection and retry.") from exc

    @staticmethod
    def instrument_master():
        from instruments.providers.fyers import FyersInstrumentMasterProvider
        return FyersInstrumentMasterProvider


class FyersTransport(data_ws.FyersDataSocket):
    """Give each connection its own SDK state and callback lifetime."""

    def __new__(cls, *args, **kwargs):
        # The SDK normally reinitializes a process-wide singleton on reconnect.
        return object.__new__(cls)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.background_flag = True


class FyersLiveFeedClient(MarketObservationClient):
    """Fyers transport and normalization; shared consumers receive canonical observations."""

    # FYERS channel 15 updates full quote fields together. The SDK's default
    # channel can emit price-only updates with cached time/volume fields.
    subscription_channel = 15

    def __init__(self):
        super().__init__()
        self._volume_lock = threading.Lock()
        self._last_cumulative_volume = {}
        self._access_token = None
        self._next_authorization_check = 0.0
        self._reconnect_at = 0.0

    def connect(self):
        return self._connect_authorized(MarketDataToken.active_access_token())

    def _connect_authorized(self, access_token):
        """Replace the source socket only at startup, renewal or reconnect."""
        # Invalidate callbacks before closing the old SDK transport. A delayed
        # authentication/tick callback must not revive a replaced connection.
        self.disconnect()
        epoch = self._transport_epoch = object()
        self._access_token = access_token
        self._next_authorization_check = time.monotonic() + 5
        self._reconnect_at = time.monotonic() + 20
        if self._sync_stop.is_set():
            return None
        if not settings.FYERS_CLIENT_ID or not access_token:
            self._subscription_error = "Authorize the FYERS market-data connection."
            logger.info("FYERS feed is waiting for market-data authorization")
            return None

        self._subscription_error = ""
        log_dir = settings.BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.socket = FyersTransport(
            access_token=f"{settings.FYERS_CLIENT_ID}:{access_token}",
            log_path=str(log_dir),
            litemode=False,
            write_to_file=False,
            reconnect=False,
            on_close=lambda message: self._on_close(message) if self._transport_epoch is epoch else None,
            on_error=lambda message: self._on_error(message) if self._transport_epoch is epoch else None,
            on_message=lambda message: self._on_message(message) if self._transport_epoch is epoch else None,
        )
        try:
            self.socket.connect()
        except Exception:
            self.disconnect()
            raise
        return self.socket

    def sync_subscriptions(self, market_requirements):
        # This runs on the control thread, never on the tick/evaluation path.
        # One local lookup every five seconds covers initial consent, expiry
        # and a newly saved daily token without polling any provider endpoint.
        now = time.monotonic()
        if now >= self._next_authorization_check:
            self._next_authorization_check = now + 5
            token = MarketDataToken.active_access_token()
            if token != self._access_token or (
                token and not self._connected.is_set() and now >= self._reconnect_at
            ):
                self._connect_authorized(token)
        super().sync_subscriptions(market_requirements)

    def subscribe_symbols(self, symbols: list[str]) -> None:
        # WebSocket subscribe frames use their own lightweight spacing and must not
        # consume the REST historical/quotes request quota.
        socket = self.socket
        if socket is None:
            raise ConnectionError('The FYERS market socket is disconnected.')
        time.sleep(0.05)
        socket.subscribe(symbols=symbols, data_type="SymbolUpdate", channel=self.subscription_channel)

    def unsubscribe_symbols(self, symbols: list[str]) -> None:
        socket = self.socket
        if socket is None:
            raise ConnectionError('The FYERS market socket is disconnected.')
        time.sleep(0.05)
        socket.unsubscribe(symbols=symbols, data_type="SymbolUpdate", channel=self.subscription_channel)
        with self._volume_lock:
            for symbol in symbols:
                self._last_cumulative_volume.pop(symbol, None)

    def disconnect(self) -> None:
        self._transport_epoch = object()
        self.mark_disconnected()
        socket, self.socket = self.socket, None
        if socket is not None:
            socket.close_connection()

    def _on_close(self, message: dict):
        logger.warning("FYERS market socket closed code=%s", message.get("code"))
        self._reconnect_at = time.monotonic() + 5
        self.mark_disconnected()

    def _on_error(self, message: dict):
        # The SDK's transport failures are exceptions; protocol errors are dicts.
        if isinstance(message, (WebSocketException, ConnectionError, ssl.SSLError, socket.gaierror)):
            logger.warning("FYERS market connection interrupted: %s", message)
            self._reconnect_at = time.monotonic() + 5
            self.mark_disconnected()
        else:
            logger.error("FYERS market socket error: %s", message)
        if isinstance(message, dict) and message.get("type") == "cn":
            self.mark_disconnected()
        if isinstance(message, dict):
            operation = {"sub": "subscribe", "unsub": "unsubscribe"}.get(message.get("type", ""))
            if message.get("code") == -300 and message.get("invalid_symbols"):
                with self._state_lock:
                    self._invalid_symbols.update(message.get("invalid_symbols", []))
                    for symbol in message.get("invalid_symbols", []):
                        self._rejected[symbol] = "The provider rejected this instrument symbol."
                    if self._pending is not None:
                        pending_operation, symbols, deadline = self._pending
                        remaining = [symbol for symbol in symbols if symbol not in self._invalid_symbols]
                        self._pending = (pending_operation, remaining, deadline) if remaining else None
                self._sync_wakeup.set()
                return
            if operation is None and self._pending is not None:
                operation = self._pending[0]
            if operation:
                self.subscription_result(operation, False, message.get("message", "Subscription failed."))

    def _on_message(self, tick: dict):
        kind = tick.get("type")
        if kind == "cn":
            if tick.get("s") == "ok":
                # The SDK's on_connect can run before its transport opens.
                # Subscribe only after the server acknowledges authentication.
                self.mark_connected()
                with self._volume_lock:
                    self._last_cumulative_volume.clear()
                logger.info("FYERS market-data authentication confirmed")
            return
        if kind == "msg" and tick.get("code") == 51001:
            self.subscription_result("subscribe", False, tick["message"])
            return
        if kind in {"sub", "unsub"}:
            self.subscription_result("subscribe" if kind == "sub" else "unsubscribe", tick["s"] == "ok")
            return
        if kind not in {"sf", "if"}:
            return
        if not tick.get("ltp") or tick["ltp"] <= 0 or not tick.get("exch_feed_time") or not tick.get("symbol"):
            return
        received_at = time.time()
        # This is a quote stream, not a trade tape. A price update can carry an
        # older last_traded_time; use the exchange feed clock for both stocks
        # and indices so current quotes cannot reopen an earlier candle.
        event_at = tick["exch_feed_time"]
        timestamp = datetime.fromtimestamp(event_at, UTC).isoformat()
        quote = {
            "price": tick["ltp"], "change_percent": tick.get("chp"), "timestamp": timestamp,
            "updated_at": datetime.fromtimestamp(received_at, UTC).isoformat(),
        }
        volume_delta = 0
        cumulative_volume = tick.get("vol_traded_today")
        if kind == "sf" and cumulative_volume is not None:
            # Track UTC/exchange day so overnight cumulative volume resets cleanly on the opening bar.
            event_day = int(event_at // 86400)
            with self._volume_lock:
                previous = self._last_cumulative_volume.get(tick["symbol"])
                if previous is not None:
                    previous_day, previous_time, previous_volume = previous
                    if event_at < previous_time:
                        return  # Do not rewind the cumulative-volume baseline either.
                    if event_day != previous_day:
                        volume_delta = max(0, cumulative_volume)
                    elif cumulative_volume < previous_volume:
                        volume_delta = 0
                    else:
                        volume_delta = cumulative_volume - previous_volume
                self._last_cumulative_volume[tick["symbol"]] = (
                    event_day,
                    event_at,
                    max(cumulative_volume, previous[2]) if (previous is not None and event_day == previous[0]) else cumulative_volume,
                )
        self.ingest_observation(tick["symbol"], quote, volume_delta, event_at, received_at)
