"""Operand facts shared by Studio, validation, research and compilation."""
from copy import deepcopy

from common.enums import OperandType, RuleType

# Technical limits protect shared preparation memory, independently of a plan's
# allowance. The same bounds are published to Studio and enforced by validation.
MAX_LOOKBACK_BARS = 10000

# The parameter contract for strategy-builder operands. This is the source of
# truth for frontend defaults/options and backend validation/evaluation. Keep
# entries JSON-serializable because the common enum endpoint exposes them.
PRICE_SOURCE_CHOICES = [
    {'value': operand.value, 'label': operand.label, 'group': 'Price'}
    for operand in (
        OperandType.OPEN, OperandType.HIGH, OperandType.LOW, OperandType.CLOSE,
        OperandType.VOLUME, OperandType.HL2, OperandType.HLC3, OperandType.OHLC4
    )
]
INDICATOR_SOURCE_CHOICES = [
    {'value': operand.value, 'label': operand.label, 'group': 'Indicators'}
    for operand in OperandType
    if operand in {
        OperandType.SMA, OperandType.EMA, OperandType.WMA, OperandType.HMA,
        OperandType.ALMA, OperandType.KAMA, OperandType.DEMA, OperandType.TEMA,
        OperandType.RSI, OperandType.ROC, OperandType.MACD,
        OperandType.BOLLINGER_BANDS, OperandType.SUPERTREND, OperandType.ADX,
        OperandType.DMI, OperandType.STOCHASTIC, OperandType.ATR, OperandType.CCI,
        OperandType.WILLIAMS_R, OperandType.OBV, OperandType.MFI,
        OperandType.PIVOT_POINT, OperandType.KELTNER_CHANNEL,
        OperandType.DONCHIAN_CHANNEL, OperandType.PARABOLIC_SAR,
        OperandType.ICHIMOKU_CLOUD, OperandType.VWAP,
    }
]

SOURCE_CHOICES = PRICE_SOURCE_CHOICES + INDICATOR_SOURCE_CHOICES

PARAMETERS = {
    OperandType.CONSTANT: [{'key': 'value', 'label': 'Value', 'type': 'number', 'default': 0, 'step': 0.01}],
    OperandType.MATH_EXPRESSION: [{'key': 'expression', 'label': 'Math Formula', 'type': 'math', 'default': {'expression': '', 'variables': {}}}],
}

SHIFT_FIELD = {'key': 'shift', 'label': 'Shift (Candles)', 'type': 'number', 'default': 0, 'min': 0, 'max': MAX_LOOKBACK_BARS, 'step': 1}

POSITION_TYPES = (
    OperandType.POSITION_PNL_PERCENTAGE, OperandType.POSITION_PNL_POINTS,
    OperandType.TRAILING_PEAK_OFFSET, OperandType.ENTRY_PRICE, OperandType.POSITION_RR_RATIO,
)
POSITION_OPERANDS = frozenset(POSITION_TYPES)

INDICATOR_OPERANDS = frozenset(OperandType(item['value']) for item in INDICATOR_SOURCE_CHOICES) | {OperandType.CANDLE_PATTERN}
GROUPS = [
    {'value': 'price_volume', 'label': 'Price Action & Volume', 'operands': [
        OperandType.LTP, OperandType.OPEN, OperandType.HIGH, OperandType.LOW,
        OperandType.CLOSE, OperandType.VOLUME, OperandType.VWAP, OperandType.HL2,
        OperandType.HLC3, OperandType.OHLC4, OperandType.CURRENT_DAY_OPEN,
        OperandType.PREV_WEEK_HIGH, OperandType.PREV_WEEK_LOW,
    ]},
    {'value': 'candles', 'label': 'Candle Analysis',
     'operands': [OperandType.CANDLE_PATTERN, OperandType.CANDLE_BODY_SIZE]},
    {'value': 'position', 'label': 'Position State (Exit)', 'operands': list(POSITION_TYPES)},
    {'value': 'math', 'label': 'Math & Constants',
     'operands': [OperandType.CONSTANT, OperandType.MATH_EXPRESSION]},
    {'value': 'indicators', 'label': 'Technical Indicators', 'operands': [kind for kind in OperandType
        if kind in INDICATOR_OPERANDS and kind not in (OperandType.VWAP, OperandType.CANDLE_PATTERN)]},
]

# Math expressions accept numeric operands only. Position-state operands need
# an open position, so they are offered only to exit-related rule groups.
_MATH_EXPRESSION_BASE_TYPES = {
    OperandType.LTP, OperandType.OPEN, OperandType.HIGH, OperandType.LOW,
    OperandType.CLOSE, OperandType.VOLUME, OperandType.VWAP, OperandType.HL2,
    OperandType.HLC3, OperandType.OHLC4, OperandType.CURRENT_DAY_OPEN,
    OperandType.PREV_WEEK_HIGH, OperandType.PREV_WEEK_LOW,
    OperandType.CANDLE_BODY_SIZE, OperandType.CONSTANT,
    *(operand for operand in INDICATOR_OPERANDS if operand != OperandType.CANDLE_PATTERN),
}


def _plugin_parameters(plugin) -> list[dict]:
    if plugin is None:
        return []
    parameters = plugin.studio_parameters()
    for field in parameters:
        if field.get('type') == 'source' and 'options' not in field:
            field['options'] = deepcopy(SOURCE_CHOICES)
    return parameters


# Each operand owns its capabilities independently of component presentation.
def _operand(kind):
    from execution.indicators import IndicatorRegistry

    position = kind in POSITION_OPERANDS
    constant = kind == OperandType.CONSTANT
    live = kind == OperandType.LTP
    context = 'position' if position else 'constant' if constant else 'market'
    observation = 'position' if position else 'constant' if constant else 'tick' if live else 'candle'
    parameters = deepcopy(PARAMETERS[kind]) if kind in PARAMETERS else _plugin_parameters(IndicatorRegistry.get(kind))
    if kind not in {OperandType.CONSTANT, OperandType.MATH_EXPRESSION} | POSITION_OPERANDS:
        parameters.append({**SHIFT_FIELD, 'editable': not live})
    return {'value': kind.value, 'label': kind.label, 'context': context,
            'observation': observation, 'source_policy': 'trade' if position else 'none' if constant else 'selectable',
            'supports_timeframe': not position and not constant and not live,
            'supports_shift': not position and not constant and not live and kind != OperandType.MATH_EXPRESSION,
            'calculation_kind': 'indicator' if kind in INDICATOR_OPERANDS else observation,
            'allowed_in': {'entry': not position, 'exit': True, 'screen': not position and not live,
                           'rolling': not position and not live, 'math': kind in _MATH_EXPRESSION_BASE_TYPES or position},
            'parameters': parameters}


OPERANDS = {kind.value: _operand(kind) for kind in OperandType}


def _custom_operand_spec(plugin) -> dict:
    parameters = _plugin_parameters(plugin)
    parameters.append({**SHIFT_FIELD, 'editable': True})
    return {
        'value': plugin.key,
        'label': plugin.label,
        'context': 'market',
        'observation': 'candle',
        'source_policy': 'selectable',
        'supports_timeframe': True,
        'supports_shift': True,
        'calculation_kind': 'indicator' if plugin.is_indicator else 'candle',
        'allowed_in': {
            'entry': True,
            'exit': True,
            'screen': True,
            'rolling': True,
            'math': plugin.allow_in_math,
        },
        'parameters': parameters,
    }


def _all_operands() -> dict[str, dict]:
    from execution.indicators import IndicatorRegistry

    combined = deepcopy(OPERANDS)
    for plugin in IndicatorRegistry.all().values():
        if plugin.key not in combined:
            combined[plugin.key] = _custom_operand_spec(plugin)
    return combined


def get_operand_parameter_config(operand_type):
    try:
        key = OperandType(operand_type).value
    except ValueError:
        key = str(operand_type).strip().upper()
    if key in OPERANDS:
        return deepcopy(OPERANDS[key]['parameters'])
    from execution.indicators import IndicatorRegistry

    plugin = IndicatorRegistry.get(key)
    if plugin is not None:
        return _custom_operand_spec(plugin)['parameters']
    raise ValueError(f'Unsupported operand type: {operand_type}')


def get_operand_parameter_defaults(operand_type):
    return {item['key']: deepcopy(item['default']) for item in get_operand_parameter_config(operand_type)}


def operand_types(context, *, math=False):
    return [kind for kind, spec in _all_operands().items()
            if spec['allowed_in'][context] and (not math or spec['allowed_in']['math'])]


def get_math_expression_operand_types(rule_type):
    return operand_types('entry' if RuleType(rule_type) == RuleType.ENTRY else 'exit', math=True)


def specification():
    from execution.indicators import IndicatorRegistry

    operands = _all_operands()
    sources = deepcopy(SOURCE_CHOICES)
    known_sources = {item['value'] for item in sources}
    groups = [{**group, 'operands': [kind.value for kind in group['operands']]} for group in GROUPS]
    groups_by_key = {group['value']: group for group in groups}
    for plugin in IndicatorRegistry.all().values():
        if plugin.allow_as_source and plugin.key not in known_sources:
            sources.append({'value': plugin.key, 'label': plugin.label, 'group': 'Indicators'})
            known_sources.add(plugin.key)
        target_group = groups_by_key.get(plugin.group) or groups_by_key['indicators']
        if plugin.key not in target_group['operands']:
            target_group['operands'].append(plugin.key)
    # Source options are large and identical for many indicators. Publish them
    # once; authoring validation retains the same resolved Python parameter schema.
    for operand in operands.values():
        for field in operand['parameters']:
            if field['type'] == 'source':
                field.pop('options', None)
                field['choice_ref'] = 'OperandSources'
    return {'operands': operands,
            'choices': {'OperandSources': sources},
            'groups': groups}
