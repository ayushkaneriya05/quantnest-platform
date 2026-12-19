export const INDICATORS = [
  { type: 'ema', label: 'EMA', search: 'exponential moving average', period: 20, source: true, multiple: true, color: '#397bdb' },
  { type: 'sma', label: 'SMA', search: 'simple moving average', period: 20, source: true, multiple: true, color: '#d97706' },
  { type: 'bands', label: 'Bollinger Bands', period: 20, source: true, multiple: true, color: '#9d72ed' },
  { type: 'vwap', label: 'Session VWAP', search: 'volume weighted average price', intraday: true, color: '#d64b8f' },
  { type: 'volume', label: 'Volume', pane: true, color: '#64748b' },
  { type: 'rsi', label: 'RSI', search: 'relative strength index', period: 14, source: true, pane: true, color: '#9d72ed' },
  { type: 'macd', label: 'MACD', search: 'moving average convergence divergence', pane: true, color: '#0891b2' },
];

export const INDICATOR_BY_TYPE = Object.fromEntries(INDICATORS.map((spec) => [spec.type, spec]));
export const INDICATOR_SOURCES = { close: 'Close', open: 'Open', high: 'High', low: 'Low', hl2: 'HL2', hlc3: 'HLC3' };
export const MAX_INDICATOR_PERIOD = 500;
export const MAX_CHART_CANDLES = 10_000;

const studyColors = ['#397bdb', '#d97706', '#9d72ed', '#0891b2', '#d64b8f', '#16a085', '#e2654f'];

export function createIndicator(type, current) {
  const spec = INDICATOR_BY_TYPE[type];
  const color = [spec.color, ...studyColors].find((candidate) => !current.some((study) => study.color === candidate));
  const period = type === 'sma' || type === 'ema' ? [20, 50, 200].find((count) =>
    !current.some((study) => study.type === type && study.period === count)) : spec.period;
  return { id: `${type}-${Date.now()}-${Math.random()}`, type, period: period ?? spec.period,
    source: 'close', color: color ?? spec.color, visible: true };
}

export function normalizeIndicators(saved) {
  // The first chart stored one toggle or period per indicator.
  const rows = Array.isArray(saved) ? saved : INDICATORS.map(({ type }) => ({
    id: type, type, period: saved?.[type], enabled: Boolean(saved?.[type]),
  })).filter(({ enabled }) => enabled);
  const seen = new Set(), single = new Set();
  return rows.flatMap((row) => {
    const spec = row && Object.hasOwn(INDICATOR_BY_TYPE, row.type) && INDICATOR_BY_TYPE[row.type];
    if (!spec || typeof row.id !== 'string' || !row.id || seen.has(row.id) || (!spec.multiple && single.has(row.type))) return [];
    seen.add(row.id); single.add(row.type);
    return [{ id: row.id, type: row.type, visible: row.visible !== false,
      period: spec.period && (Number.isInteger(row.period) && row.period >= 2 && row.period <= MAX_INDICATOR_PERIOD ? row.period : spec.period),
      source: spec.source && Object.hasOwn(INDICATOR_SOURCES, row.source) ? row.source : 'close',
      color: /^#[0-9a-f]{6}$/i.test(row.color) ? row.color : spec.color }];
  });
}

export function indicatorLabel(study) {
  const spec = INDICATOR_BY_TYPE[study.type];
  return spec.period ? `${spec.label} ${study.period} ${INDICATOR_SOURCES[study.source]}` : spec.label;
}

export function indicatorHistoryDepth(studies) {
  const longest = Math.max(0, ...studies.filter(({ visible }) => visible).map(({ period, type }) =>
    period ? period * (type === 'ema' || type === 'rsi' ? 3 : 1) : type === 'macd' ? 80 : 0));
  return longest ? [200, 400, 800, 1000].find((size) => size >= 100 + longest) ?? 1000 : 0;
}

export const isIntraday = (interval) => interval.endsWith('m') || interval.endsWith('H');

export function candleIndex(rows, time) {
  let low = 0, high = rows.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (rows[mid].time < time) low = mid + 1;
    else high = mid;
  }
  return low;
}

// Drawing anchors use timestamps and prices so they survive older pages and zooming.
export function timeToIndex(rows, time) {
  if (rows.length < 2) return 0;
  const index = Math.max(1, Math.min(rows.length - 1, candleIndex(rows, time)));
  const left = rows[index - 1].time;
  return index - 1 + (time - left) / (rows[index].time - left);
}

export function indexToTime(rows, index) {
  if (rows.length < 2) return rows[0]?.time;
  const left = Math.max(0, Math.min(rows.length - 2, Math.floor(index)));
  return rows[left].time + (index - left) * (rows[left + 1].time - rows[left].time);
}

export function mergeCandles(current, incoming) {
  if (!incoming.length) return current;
  let result;
  if (!current.length) {
    result = [...incoming].sort((a, b) => a.time - b.time);
  } else if (incoming[incoming.length - 1].time < current[0].time) {
    // O(N) fast-path for scroll-back pagination prepends without overlap.
    result = [...incoming, ...current];
  } else if (incoming[0].time > current[current.length - 1].time) {
    // O(N) fast-path for forward appends without overlap.
    result = [...current, ...incoming];
  } else {
    const merged = new Map(current.map((row) => [row.time, row]));
    for (const row of incoming) {
      const prior = merged.get(row.time);
      if (!prior || (row.revision ?? 0) >= (prior.revision ?? 0)) merged.set(row.time, row);
    }
    result = [...merged.values()].sort((a, b) => a.time - b.time);
  }
  return result.length > MAX_CHART_CANDLES ? result.slice(result.length - MAX_CHART_CANDLES) : result;
}

export const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

// Restore the accumulator just before a revised forming candle. Recent ticks
// update one value per enabled series without rebuilding the loaded history.
function sourceValue(row, source) {
  if (!row) return 0;
  if (source === 'hl2') return (row.high + row.low) / 2;
  if (source === 'hlc3') return (row.high + row.low + row.close) / 3;
  return row[source];
}

export function calculateIndicators(rows, indicators, previous, start = 0) {
  if (!start) previous = Object.create(null);
  for (const { id, type, period, source } of indicators) {
    if (type === 'volume') continue;
    const values = previous[id] || (previous[id] = []);
    for (let i = Math.min(start, values.length); i < rows.length; i++) {
      const row = rows[i], before = values[i - 1], input = sourceValue(row, source);
      let point;
      if (type === 'sma' || type === 'bands') {
        const removed = i >= period ? sourceValue(rows[i - period], source) : 0;
        const sum = (before?.sum ?? 0) + input - removed;
        const mean = sum / period;
        const lines = i + 1 < period ? [] : [mean];
        if (lines.length && type === 'bands') {
          // Numerically stable windowed variance (avoids catastrophic cancellation on large prices).
          let m2 = 0;
          for (let j = i - period + 1; j <= i; j += 1) {
            const diff = sourceValue(rows[j], source) - mean;
            m2 += diff * diff;
          }
          const width = 2 * Math.sqrt(Math.max(0, m2 / period));
          lines.push(mean + width, mean - width);
        }
        point = { sum, lines };
      } else if (type === 'ema') {
        const sum = (before?.sum ?? 0) + input;
        const ema = i < period - 1 ? null : i === period - 1 ? sum / period : before.ema + (input - before.ema) * 2 / (period + 1);
        point = { sum, ema, lines: ema === null ? [] : [ema] };
      } else if (type === 'vwap') {
        const reset = row.session_open !== rows[i - 1]?.session_open;
        const complete = row.session_open != null && (reset ? row.session_start || row.time === row.session_open : before?.complete);
        const volume = (reset ? 0 : before?.volume ?? 0) + (row.volume || 0);
        const turnover = (reset ? 0 : before?.turnover ?? 0) + sourceValue(row, 'hlc3') * (row.volume || 0);
        point = { complete, volume, turnover, lines: complete && volume > 0 ? [turnover / volume] : [] };
      } else if (type === 'rsi') {
        const change = i ? input - sourceValue(rows[i - 1], source) : 0;
        const gain = Math.max(0, change), loss = Math.max(0, -change);
        const up = i <= period ? (before?.up ?? 0) + gain : before.up - before.up / period + gain;
        const down = i <= period ? (before?.down ?? 0) + loss : before.down - before.down / period + loss;
        point = { up, down, lines: i < period ? [] : [down ? 100 - 100 / (1 + up / down) : up ? 100 : 50] };
      } else {
        const fast = before ? before.fast + (input - before.fast) * 2 / 13 : input;
        const slow = before ? before.slow + (input - before.slow) * 2 / 27 : input;
        const macd = fast - slow;
        const signal = before ? before.signal + (macd - before.signal) * 2 / 10 : macd;
        point = { fast, slow, signal, lines: i < 33 ? [] : [macd, signal, macd - signal] };
      }
      values[i] = point;
    }
    values.length = rows.length;
  }
  return previous;
}
