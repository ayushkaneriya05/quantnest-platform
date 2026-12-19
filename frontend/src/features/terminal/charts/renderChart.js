import { formatNumber } from '@/shared/utils/formatters';
import { clamp, INDICATOR_BY_TYPE, timeToIndex } from './chartModel';
import { drawingGeometry } from './drawings';
import { crosshairTime, timeMarks } from './timeAxis';

const FONT = '11px system-ui, sans-serif';
const AXIS_HEIGHT = 25;
const TAG_HEIGHT = 18;
const compact = (value) => formatNumber(value, { notation: 'compact', maximumFractionDigits: 1, minimumFractionDigits: 0 });

function scale(low, high, top, height, log = false) {
  const transform = log ? Math.log : (value) => value;
  const inverse = log ? Math.exp : (value) => value;
  const min = transform(low), max = transform(high), span = max - min || 1;
  return { top, bottom: top + height, min, max, log,
    y: (value) => top + (max - transform(value)) / span * height,
    value: (y) => inverse(max - (y - top) / Math.max(height, 1) * span) };
}

function niceStep(size) {
  const magnitude = 10 ** Math.floor(Math.log10(size || 1));
  return ([1, 2, 2.5, 5, 10].find((step) => step * magnitude >= size) ?? 10) * magnitude;
}

function axisValues(bounds, height) {
  const count = Math.max(1, Math.floor(height / 37));
  if (bounds.log) return Array.from({ length: count + 1 }, (_, i) => Math.exp(bounds.min + (bounds.max - bounds.min) * i / count));
  const step = niceStep((bounds.max - bounds.min) / count);
  const first = Math.ceil(bounds.min / step) * step;
  return Array.from({ length: Math.min(count + 2, Math.max(0, Math.floor((bounds.max - first) / step) + 1)) }, (_, i) => first + i * step);
}

function paneScale(type, points, rows, start, end, top, height) {
  let low = 0, high = type === 'rsi' ? 100 : 1e-10;
  if (type !== 'rsi') for (let i = start; i < end; i++) {
    const values = type === 'volume' ? [rows[i].volume || 0] : points?.[i]?.lines ?? [];
    low = Math.min(low, ...values); high = Math.max(high, ...values);
  }
  return scale(low, high, top, height);
}

export function chartLayout(ctx, chart) {
  const { rows, indicators, studies, width, height, spacing, right, precision } = chart;
  ctx.font = FONT;
  const formatPrice = (price) => formatNumber(price, { maximumFractionDigits: precision });
  const axisWidth = clamp(Math.ceil(ctx.measureText(formatPrice(Math.max(rows.at(-1)?.high ?? 0, chart.latestPrice() ?? 0))).width) + 18, 62, 115);
  const plotWidth = Math.max(1, width - axisWidth), bottom = Math.max(1, height - AXIS_HEIGHT);
  const from = right - plotWidth / spacing;
  const start = Math.max(0, Math.floor(from)), end = Math.min(rows.length, Math.ceil(right) + 1);
  const overlays = indicators.filter(({ type }) => !INDICATOR_BY_TYPE[type].pane);
  const lower = indicators.filter(({ type }) => INDICATOR_BY_TYPE[type].pane);
  const paneHeight = lower.length ? Math.min(112, Math.floor(bottom * .49 / lower.length)) : 0;
  const priceHeight = bottom - lower.length * paneHeight;
  let low = Infinity, high = -Infinity;
  for (let i = start; i < end; i++) {
    const candle = rows[i];
    low = Math.min(low, chart.kind === 'candles' || chart.kind === 'bars' ? candle.low : candle.close);
    high = Math.max(high, chart.kind === 'candles' || chart.kind === 'bars' ? candle.high : candle.close);
    for (const { id } of overlays) {
      for (const value of studies[id]?.[i]?.lines || []) { low = Math.min(low, value); high = Math.max(high, value); }
    }
  }
  if (!Number.isFinite(low)) { low = 0; high = 1; }
  const log = chart.log && low > 0;
  if (chart.priceRange?.log === log) [low, high] = chart.priceRange.values;
  else if (log) {
    const margin = Math.max(Math.log(high / low) * .085, .00025);
    low /= Math.exp(margin); high *= Math.exp(margin);
  } else {
    const margin = Math.max((high - low) * .085, (Math.abs(high) || 1) * .00025);
    low -= margin; high += margin;
  }
  const price = scale(low, high, 0, priceHeight, log);
  const panes = lower.map((indicator, index) => ({ indicator,
    bounds: paneScale(indicator.type, studies[indicator.id], rows, start, end, priceHeight + paneHeight * index, paneHeight) }));
  const x = (index) => (index - from) * spacing;
  return { width: plotWidth, fullWidth: width, height: bottom, start, end, spacing, formatPrice, price, panes, overlays,
    index: (screenX) => from + screenX / spacing, x,
    xAtTime: (time) => x(timeToIndex(rows, time)) };
}

function stroke(ctx, x1, y1, x2, y2, color) {
  ctx.beginPath(); ctx.strokeStyle = color; ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
}

function tagged(ctx, label, x, y, maxWidth, color, textColor) {
  const width = Math.min(maxWidth, ctx.measureText(label).width + 10);
  if (width <= 10) return;
  ctx.fillStyle = color; ctx.fillRect(x, y, width, TAG_HEIGHT);
  ctx.fillStyle = textColor; ctx.textBaseline = 'middle'; ctx.fillText(label, x + 5, y + TAG_HEIGHT / 2, width - 10);
}

function grid(ctx, layout, pane, palette, formatter) {
  const { width, fullWidth } = layout;
  stroke(ctx, 0, pane.bottom + .5, fullWidth, pane.bottom + .5, palette.border);
  for (const value of axisValues(pane, pane.bottom - pane.top)) {
    const y = Math.round(pane.y(value)) + .5;
    if (y < pane.top + 7 || y > pane.bottom - 7) continue;
    stroke(ctx, 0, y, width, y, palette.grid);
    ctx.textBaseline = 'middle'; ctx.fillStyle = palette.text;
    ctx.fillText(formatter(value), width + 6, y);
  }
}

function series(ctx, layout, pane, getter, color, area = false) {
  ctx.beginPath();
  let firstX, lastX, connected = false;
  for (let i = Math.max(0, layout.start - 1); i < layout.end; i++) {
    const value = getter(i);
    if (!Number.isFinite(value) || pane.log && value <= 0) { connected = false; continue; }
    const x = layout.x(i), y = pane.y(value);
    if (!connected) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    firstX ??= x; lastX = x; connected = true;
  }
  if (firstX === undefined) return;
  ctx.strokeStyle = color; ctx.lineWidth = 1.45; ctx.stroke(); ctx.lineWidth = 1;
  if (area) {
    ctx.lineTo(lastX, pane.bottom); ctx.lineTo(firstX, pane.bottom); ctx.closePath();
    const gradient = ctx.createLinearGradient(0, pane.top, 0, pane.bottom);
    gradient.addColorStop(0, `${color}55`); gradient.addColorStop(1, `${color}04`);
    ctx.fillStyle = gradient; ctx.fill();
  }
}

function drawPrices(ctx, chart, layout) {
  const { rows, kind, palette } = chart, { price, spacing } = layout;
  if (kind === 'line' || kind === 'area') {
    series(ctx, layout, price, (i) => rows[i]?.close, palette.line, kind === 'area');
    return;
  }
  const body = Math.max(1, Math.floor(spacing * .67));
  const halfBody = body / 2;
  // Batch up-candles and down-candles into two Canvas paths (eliminating 2N state/stroke calls).
  for (const isUp of [true, false]) {
    const color = isUp ? palette.up : palette.down;
    ctx.beginPath();
    ctx.strokeStyle = color;
    for (let i = layout.start; i < layout.end; i++) {
      const row = rows[i];
      if ((row.close >= row.open) !== isUp) continue;
      const x = Math.round(layout.x(i)) + .5;
      ctx.moveTo(x, price.y(row.high));
      ctx.lineTo(x, price.y(row.low));
      if (kind === 'bars') {
        const openY = price.y(row.open), closeY = price.y(row.close);
        ctx.moveTo(x - halfBody, openY); ctx.lineTo(x, openY);
        ctx.moveTo(x, closeY); ctx.lineTo(x + halfBody, closeY);
      }
    }
    ctx.stroke();
    if (kind !== 'bars') {
      ctx.fillStyle = color;
      for (let i = layout.start; i < layout.end; i++) {
        const row = rows[i];
        if ((row.close >= row.open) !== isUp) continue;
        const x = Math.round(layout.x(i)) + .5;
        const openY = price.y(row.open), closeY = price.y(row.close);
        ctx.fillRect(x - halfBody, Math.min(openY, closeY), body, Math.max(1, Math.abs(closeY - openY)));
      }
    }
  }
}

function drawAnnotations(ctx, chart, layout) {
  const { drawings, preview, selected, palette } = chart;
  for (const drawing of preview ? [...drawings, preview] : drawings) {
    const { anchors, lines, box } = drawingGeometry(drawing, layout);
    const color = drawing.id === selected ? palette.line : palette.accent;
    let lastLabelY = Infinity;
    if (box) { ctx.fillStyle = `${color}18`; ctx.fillRect(box.x, box.y, box.w, box.h); }
    for (const { x1, y1, x2, y2, label } of lines) {
      stroke(ctx, x1, y1, x2, y2, color);
      if (label && y1 >= 0 && y1 <= layout.price.bottom && Math.abs(y1 - lastLabelY) >= 13) {
        lastLabelY = y1;
        ctx.fillStyle = color; ctx.textBaseline = 'bottom';
        const x = clamp(Math.min(x1, x2) + 4, 4, Math.max(4, layout.width - ctx.measureText(label).width - 4));
        ctx.fillText(label, x, Math.max(13, y1 - 2));
      }
    }
    if (drawing.id === selected || drawing === preview) for (const a of anchors) {
      ctx.beginPath(); ctx.arc(a.x, a.y, 3, 0, Math.PI * 2);
      ctx.fillStyle = palette.background; ctx.fill(); ctx.strokeStyle = color; ctx.stroke();
    }
  }
}

function drawPane(ctx, chart, layout, { indicator, bounds: pane }) {
  const { rows, studies, palette } = chart, { start, end, spacing } = layout;
  const { id, type, color } = indicator, points = studies[id];
  const format = type === 'volume' ? compact : layout.formatPrice;
  grid(ctx, layout, pane, palette, format);
  ctx.save(); ctx.beginPath(); ctx.rect(0, pane.top, layout.width, pane.bottom - pane.top); ctx.clip();
  if (type === 'rsi') {
    ctx.save(); ctx.setLineDash([3, 3]);
    for (const level of [30, 70]) stroke(ctx, 0, pane.y(level), layout.width, pane.y(level), palette.border);
    ctx.restore(); series(ctx, layout, pane, (i) => points?.[i]?.lines[0], color);
  } else {
    const barWidth = Math.max(1, spacing * .65), baseline = pane.y(0);
    for (let i = start; i < end; i++) {
      const row = rows[i], value = type === 'volume' ? row.volume || 0 : points?.[i]?.lines[2];
      if (!Number.isFinite(value)) continue;
      const up = type === 'volume' ? row.close >= row.open : value >= 0, y = pane.y(value);
      ctx.fillStyle = `${up ? palette.up : palette.down}80`;
      ctx.fillRect(layout.x(i) - barWidth / 2, Math.min(y, baseline), barWidth, Math.abs(y - baseline));
    }
    if (type === 'macd') {
      series(ctx, layout, pane, (i) => points?.[i]?.lines[0], color);
      series(ctx, layout, pane, (i) => points?.[i]?.lines[1], palette.accent);
    }
  }
  ctx.restore();
  const last = type === 'volume' ? rows.at(-1).volume : points?.at(-1)?.lines[0];
  drawScaleTags(ctx, layout, pane, [{ value: last, color }], format);
}

function drawScaleTags(ctx, layout, bounds, tags, format) {
  const top = bounds.top, bottom = bounds.bottom - TAG_HEIGHT, gap = TAG_HEIGHT + 1;
  const placed = tags.map((tag) => ({ ...tag, y: bounds.y(tag.value) }))
    .filter(({ value, y }) => Number.isFinite(value) && y >= top && y <= bounds.bottom)
    .slice(0, Math.floor((bounds.bottom - top) / gap))
    .sort((a, b) => a.y - b.y);
  let previous = top - gap;
  // Keep badges legible when several averages converge on the same price.
  placed.forEach((tag, i) => {
    tag.y = clamp(tag.y - TAG_HEIGHT / 2, previous + gap, bottom - (placed.length - i - 1) * gap);
    previous = tag.y;
    const hex = Number.parseInt(tag.color.slice(1), 16);
    const linear = (channel) => channel < 11 ? channel / 3294.6 : ((channel / 255 + .055) / 1.055) ** 2.4;
    const luminance = .2126 * linear(hex >>> 16) + .7152 * linear((hex >>> 8) & 255) + .0722 * linear(hex & 255);
    tagged(ctx, format(tag.value), layout.width + 1, tag.y, layout.fullWidth - layout.width - 1,
      tag.color, luminance > .179 ? '#020617' : '#ffffff');
  });
}

export function renderChart(ctx, chart) {
  const { rows, width, height, palette, hover, interval, studies } = chart;
  const layout = chartLayout(ctx, chart);
  const { price, formatPrice } = layout;
  ctx.fillStyle = palette.background; ctx.fillRect(0, 0, width, height);
  grid(ctx, layout, price, palette, formatPrice);
  if (!rows.length) return layout;
  ctx.textBaseline = 'middle';
  for (const { x, label, left, priority } of timeMarks(rows, interval, layout, (label) => ctx.measureText(label).width)) {
    stroke(ctx, x, 0, x, layout.height + 4, priority ? palette.border : palette.grid);
    ctx.fillStyle = priority ? palette.axisStrong : palette.text;
    ctx.fillText(label, left, layout.height + 13);
  }
  ctx.save(); ctx.beginPath(); ctx.rect(0, 0, layout.width, price.bottom); ctx.clip();
  drawPrices(ctx, chart, layout);
  for (const { id, type, color } of layout.overlays) {
    series(ctx, layout, price, (i) => studies[id]?.[i]?.lines[0], color);
    if (type === 'bands') for (const band of [1, 2]) series(ctx, layout, price, (i) => studies[id]?.[i]?.lines[band], color);
  }
  drawAnnotations(ctx, chart, layout);
  ctx.restore();
  layout.panes.forEach((pane) => drawPane(ctx, chart, layout, pane));
  stroke(ctx, layout.width + .5, 0, layout.width + .5, layout.height, palette.border);
  const last = rows.at(-1), lastPrice = chart.latestPrice();
  const lastY = price.y(lastPrice), color = lastPrice >= last.open ? palette.up : palette.down;
  if (lastY >= 0 && lastY <= price.bottom) {
    ctx.setLineDash([2, 3]); stroke(ctx, 0, lastY, layout.width, lastY, color); ctx.setLineDash([]);
  }
  const tags = layout.overlays.map(({ id, color: lineColor }) => ({ value: studies[id]?.at(-1)?.lines[0], color: lineColor }));
  drawScaleTags(ctx, layout, price, [{ value: lastPrice, color }, ...tags], formatPrice);
  if (hover && hover.x >= 0 && hover.x < layout.width && hover.y >= 0 && hover.y < layout.height) {
    const index = Math.round(layout.index(hover.x)), observed = rows[index];
    const x = observed ? layout.x(index) : hover.x;
    ctx.setLineDash([4, 4]); stroke(ctx, x, 0, x, layout.height, palette.text);
    stroke(ctx, 0, hover.y, layout.width, hover.y, palette.text); ctx.setLineDash([]);
    const activePane = layout.panes.find(({ bounds }) => hover.y >= bounds.top && hover.y < bounds.bottom);
    const bounds = activePane?.bounds ?? price, format = activePane?.indicator.type === 'volume' ? compact : formatPrice;
    if (bounds.bottom - bounds.top >= TAG_HEIGHT) tagged(ctx, format(bounds.value(hover.y)), layout.width + 1,
      clamp(hover.y - TAG_HEIGHT / 2, bounds.top, bounds.bottom - TAG_HEIGHT), width - layout.width - 1, palette.crosshair, '#f8fafc');
    if (observed) {
      const label = crosshairTime(observed.time, interval);
      const labelWidth = ctx.measureText(label).width + 10;
      tagged(ctx, label, clamp(x - labelWidth / 2, 0, Math.max(0, layout.width - labelWidth)), layout.height + 2,
        layout.width, palette.crosshair, '#f8fafc');
    }
  }
  return layout;
}
