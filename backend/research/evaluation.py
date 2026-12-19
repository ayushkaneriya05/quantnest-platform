"""Completed-candle screening through the execution kernel; never creates orders."""

import hashlib
import json
import math
import time
from datetime import timedelta
from heapq import merge
from itertools import groupby
from math import isfinite

import pandas as pd
from common.enums import ComparisonOperator, ExecutionMode, OperandType
from strategies.specification.operands import operand_types
from django.conf import settings
from django.core.cache import caches
from django.db.models import Exists, OuterRef
from execution.compiler import FeatureGraph, Program, compile_strategy, historical_source_windows
from execution.engine import EvaluationUnit
from execution.types import Candle, Tick
from instruments.models import Instrument
from marketdata.calendar import MarketSessionCalendar, ObservedSessions
from marketdata.candles import available_frame, prepare_frames
from marketdata.contracts import source_timeframe
from marketdata.history import data_revision
from marketdata.models import Candle as StoredCandle
from marketdata.quotes import read_quote
from rest_framework.exceptions import ValidationError

from .models import ACTIVE_RUN_STATUSES, ResearchRun
from .validation import json_data

SCREEN_OPERAND_TYPES = sorted(operand_types('screen'))
cache = caches["research"]


def analysis_configuration(arguments, default_timeframe):
    """Numeric observations and optional nested conditions share Studio's compiler."""
    timeframe = arguments.get('timeframe', default_timeframe)
    outputs = {}
    for item in arguments.get('indicators', []):
        if set(item) != {'name', 'expression'} or not isinstance(item['name'], str) or not item['name'].strip():
            raise ValidationError('Each indicator needs a unique name and a numeric expression tree.')
        if item['name'] in outputs:
            raise ValidationError('Indicator names must be unique.')
        outputs[item['name']] = item['expression']
    return {'time_rule': {'candle_timeframe': timeframe}, 'expressions': arguments.get('expressions', {}),
            'rule_groups': [{'rule_type': 'ENTRY', 'condition': arguments['condition']}] if arguments.get('condition') else [],
            'numeric_outputs': outputs}


def compile_conditions(config: dict, calendar) -> Program:
    """Validate research inputs before requesting history; reuse its warmup plan."""
    program = compile_strategy(
        {
            **config,
            "entry_order_config": {},
            "exit_order_config": {},
            "time_rule": {**config["time_rule"], "timezone": str(calendar.zone)},
        },
        0,
        calendar=calendar,
        numeric_outputs=config.get('numeric_outputs', {}),
    )
    if any(group.tick_sensitive for group in program.groups) or any(value.tick_sensitive for value in program.outputs.values()):
        raise ValueError(
            "Historical research requires completed-candle operands. Use CLOSE instead of LTP; position operands require a trading position."
        )
    return program


def evaluate_conditions(program: Program, frames: dict, *, as_of) -> dict:
    """Evaluate each comparison on its latest completed inputs, with a prior input sample for crosses."""
    base = frames[program.base_timeframe]
    observed = base.index[base.index <= as_of]
    if len(observed) < 2:
        raise ValueError("Research requires at least two completed base candles.")
    graph = FeatureGraph(ObservedSessions(program.calendar.zone), capacity=max(program.counts.values()) + 2)
    graph.register(program)
    unit = EvaluationUnit((ExecutionMode.BACKTEST, 0, 'research', 'primary'), (ExecutionMode.BACKTEST, 0), program)

    def completions(timeframe, frame):
        for row in frame.itertuples():
            at = row.Index.to_pydatetime()
            if at > as_of:
                break
            # Features use completion/session identity; opening time is not used
            # for historical rule evaluation or simulated fills here.
            yield (
                at,
                timeframe,
                Candle(at - timedelta(microseconds=1), at, row.open, row.high, row.low, row.close, row.volume),
            )

    recent = {tf: frame.index[frame.index <= as_of][-2:] for tf, frame in frames.items()}
    for _, events in groupby(merge(*(completions(tf, frames[tf]) for tf in program.counts)), key=lambda item: item[0]):
        for _, timeframe, candle in events:
            graph.append(timeframe, candle)
    if not graph.ready(program, as_of):
        raise ValueError("Insufficient completed candles for configured warmup.")

    def dependencies(operand):
        if operand.variables:
            for _, child in operand.variables:
                yield from dependencies(child)
        elif operand.kind != OperandType.CONSTANT:
            yield operand.timeframe

    def sampling_times(*operands):
        return sorted({stamp for operand in operands for tf in dependencies(operand) for stamp in recent[tf]})

    def tick_at(at):
        unit.expression_values.clear()
        unit.expression_samples.clear()
        return Tick("", 0, at.to_pydatetime(), 0.0)

    operands = []
    for rule in program.groups[0].rules if program.groups else ():
        times = sampling_times(rule.left, rule.right)
        latest = times[-1] if times else observed[-1]
        if rule.comparison in (ComparisonOperator.CROSSES_ABOVE, ComparisonOperator.CROSSES_BELOW):
            if len(times) < 2:
                raise ValueError("A crossing requires two completed input observations.")
            previous_left, previous_right, _, _ = unit.evaluate_rule(rule, graph, tick_at(times[-2]))
            if not (isfinite(previous_left) and isfinite(previous_right)):
                raise ValueError("The previous crossing inputs are unavailable after warmup.")
        left, right, hit, _ = unit.evaluate_rule(rule, graph, tick_at(latest))
        operands.append({"a": _finite_number(left), "b": _finite_number(right), "passed": hit,
                         "comparison": rule.comparison, "observed_at": latest})
    indicators = {}
    for name, value in program.outputs.items():
        times = sampling_times(value)
        indicators[name] = _finite_number(unit.value(value, graph, tick_at(times[-1] if times else observed[-1])))
    from execution.expressions import boolean_result
    matched = boolean_result(program.groups[0].conditions, [item['passed'] for item in operands]) if program.groups else True
    return {'operand_values': operands, 'indicators': indicators, 'matched': matched is True}


def _closed_data(run, instrument, program, *, stored_only=False):
    calendar = program.calendar
    base, requirements, depths = program.base_timeframe, program.counts, program.sources
    timeframes = frozenset(requirements)
    windows = historical_source_windows(timeframes, depths, calendar, run.as_of, run.as_of)
    start = min(left for left, _ in windows.values())
    revision = data_revision(instrument.sym_ticker)
    cache_key = f"research:frames:observed:{instrument.pk}:{run.as_of.isoformat()}:{revision}:{calendar.timezone_name}"
    stored = cache.get(cache_key)
    if stored and stored["start"] <= start and timeframes <= set(stored["frames"]):
        if all(
            len(stored["frames"][tf]) >= max(requirements.get(tf, 20), 21 if tf == base else 0) for tf in timeframes
        ):
            return program, stored["frames"], stored["quality"]
    loaded, data_quality = prepare_frames(instrument, timeframes, windows, calendar, skip_acquire=stored_only)
    frames, quality = {}, data_quality["timeframes"]
    for timeframe in [base, *sorted(timeframes - {base})]:
        coverage = quality[timeframe]
        frame = loaded.get(timeframe)
        if frame is None or frame.empty:
            raise ValidationError(
                f"Historical {timeframe} data is unavailable or still pending: {coverage.get('error') or 'no completed observations'}."
            )
        frame = available_frame(frame)
        frame = frame.loc[frame.index <= run.as_of]
        if len(frame) < max(requirements.get(timeframe, 20), 21 if timeframe == base else 0):
            raise ValidationError(f"Insufficient completed {timeframe} candles for configured warmup.")
        frames[timeframe] = frame
    revision = max(item["revision"] for item in quality.values())
    cache_key = f"research:frames:observed:{instrument.pk}:{run.as_of.isoformat()}:{revision}:{calendar.timezone_name}"
    if data_quality["complete"]:
        cache.set(cache_key, {"start": start, "frames": frames, "quality": quality}, settings.RESEARCH_TIMEOUT_SECONDS + 60)
    return program, frames, quality


def _finite_number(value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValidationError("The configured operand has no valid value after warmup.")
    return number


def _screen_metrics(frame, close):
    previous = frame.iloc[-21:-1]
    if len(previous) != 20:
        return {"relative_volume_20": None, "average_traded_value_20": None, "change_pct": None}
    average_volume = float(previous["volume"].mean())
    return {
        "relative_volume_20": float(frame["volume"].iloc[-1]) / average_volume if average_volume > 0 else None,
        "average_traded_value_20": float((previous["close"] * previous["volume"]).mean()),
        "change_pct": (close / float(previous["close"].iloc[-1]) - 1) * 100 if previous["close"].iloc[-1] > 0 else None,
    }


def market_rows(run, config, comparison=False, *, instrument_ids=None, charts=False, screen=False):
    from .services import update_active_run

    rows, excluded = [], []
    programs = {}
    ids = instrument_ids if instrument_ids is not None else run.request.get('instrument_ids', [])
    if not ids:
        raise ValidationError("Find instruments or select a watchlist before analyzing market data.")
    stored_only = screen and bool(run.request.get("stock_universe"))
    instruments = Instrument.objects.in_bulk(ids)
    no_history = set()
    if stored_only:
        source = source_timeframe(config["time_rule"]["candle_timeframe"])
        candles = StoredCandle.objects.filter(symbol=OuterRef("sym_ticker"), provider=settings.MARKET_DATA_PROVIDER,
                                             timeframe=source, provider_confirmed=True, time__lt=run.as_of)
        no_history = set(Instrument.objects.filter(pk__in=ids).filter(~Exists(candles)).values_list("pk", flat=True))
    last_cancel_check = 0.0
    last_progress_write = 0.0
    deadline = time.monotonic() + settings.RESEARCH_TIMEOUT_SECONDS - 15
    for idx, instrument_id in enumerate(ids):
        now_mono = time.monotonic()
        if idx == 0 or now_mono - last_cancel_check >= 0.5:
            last_cancel_check = now_mono
            if not ResearchRun.objects.filter(pk=run.pk, status__in=ACTIVE_RUN_STATUSES).exists():
                raise ValidationError("Research was cancelled.")
        instrument = instruments.get(instrument_id)
        if not instrument:
            excluded.append(
                {"instrument_id": instrument_id, "reason": "Instrument is no longer in the catalog."}
            )
            continue
        if screen and now_mono >= deadline:
            excluded.extend({"instrument_id": key, "symbol": instruments[key].symbol if key in instruments else "",
                             "reason": "Scan time limit reached before evaluation."} for key in ids[idx:])
            break
        if instrument_id in no_history:
            excluded.append({"instrument_id": instrument_id, "symbol": instrument.symbol,
                             "reason": "No stored source candles for this timeframe."})
            continue
        try:
            if now_mono - last_progress_write >= 0.5:
                last_progress_write = now_mono
                update_active_run(run.pk, progress_message=f"Evaluating {instrument.symbol} ({idx + 1}/{len(ids)})")
            key = instrument.exchange, instrument.segment
            if key not in programs:
                programs[key] = compile_conditions(config, MarketSessionCalendar.for_instrument(instrument))
            program, frames, quality = _closed_data(run, instrument, programs[key], stored_only=stored_only)
            frame = frames[program.base_timeframe]
            frame_signature = [
                (
                    tf,
                    quality[tf]["revision"],
                    quality[tf]["updated_at"],
                    len(values),
                    str(values.index[0]),
                    str(values.index[-1]),
                )
                for tf, values in sorted(frames.items())
            ]
            signature = json.dumps(
                json_data([config, frame_signature, program.calendar.signature, run.as_of]), sort_keys=True
            )
            evaluation_key = (
                f"research:evaluation:v3:{instrument.pk}:{hashlib.sha256(signature.encode()).hexdigest()}"
            )
            evaluated = cache.get(evaluation_key)
            if evaluated is None:
                evaluated = evaluate_conditions(program, frames, as_of=run.as_of)
                cache.set(evaluation_key, evaluated, settings.RESEARCH_TIMEOUT_SECONDS + 60)
            quote = None if screen else read_quote(instrument.sym_ticker)
            if quote:
                observed_at, updated_at = quote['timestamp'], quote['updated_at']
                if (not quote["available"] or observed_at is None or updated_at is None
                        or pd.Timestamp(observed_at) > run.as_of or pd.Timestamp(updated_at) > run.as_of):
                    quote = None
            reference = _finite_number(frame["close"].iloc[-21])
            close = _finite_number(frame["close"].iloc[-1])
            if reference <= 0 or close <= 0:
                raise ValidationError("Historical prices must be positive for return calculations.")
            returns = frame["close"].pct_change().dropna().tail(20)
            rows.append(
                {
                    "instrument_id": instrument.pk,
                    "symbol": instrument.symbol,
                    "name": instrument.name,
                    "exchange": instrument.exchange,
                    "instrument_type": instrument.instrument_type,
                    "ticker": instrument.sym_ticker,
                    **evaluated,
                    "close": close,
                    "volume": _finite_number(frame["volume"].iloc[-1]),
                    "return_20_bars_pct": (close / reference - 1) * 100,
                    "volatility_20_bars_pct": _finite_number(returns.std(ddof=1) * 100),
                    **(_screen_metrics(frame, close) if screen else {}),
                    "observed_at": frame.index[-1],
                    "quote": quote,
                    "coverage": quality,
                    "chart": [
                        {
                            "time": value.Index,
                            **{key: _finite_number(getattr(value, key)) for key in ("open", "high", "low", "close", "volume")},
                        }
                        for value in frame.tail(120).itertuples()
                    ]
                    if charts and (not screen or evaluated["matched"])
                    else [],
                }
            )
        except (ValidationError, ValueError, TypeError, KeyError) as exc:
            excluded.append({"instrument_id": instrument.pk, "symbol": instrument.symbol, "reason": str(exc)})
    matched = sum(row["matched"] for row in rows)
    evaluated = len(rows)
    if screen:
        # Keep unavailable stocks searchable through the same paged evidence
        # endpoint without embedding a whole exchange in the run metadata.
        for item in excluded:
            instrument = instruments.get(item["instrument_id"])
            rows.append({
                "instrument_id": item["instrument_id"],
                "symbol": item.get("symbol") or str(item["instrument_id"]),
                "name": instrument.name if instrument else "",
                "ticker": instrument.sym_ticker if instrument else "",
                "unavailable_reason": item["reason"],
            })
    return json_data(
        {
            "timeframe": config["time_rule"]["candle_timeframe"],
            "as_of": run.as_of,
            "total": len(ids),
            "evaluated": evaluated,
            "matched": matched,
            "rows": rows if comparison or screen else [row for row in rows if row.get("matched")],
            "excluded": [] if screen else excluded,
            "excluded_count": len(excluded),
            **({"screen_results": True, "stored_only": stored_only, "unavailable_rows": True} if screen else {}),
            "conditions": config['rule_groups'][0] if config['rule_groups'] else None,
        }
    )
