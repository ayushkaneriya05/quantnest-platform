import { calculateIndicators, candleIndex, clamp, indexToTime, MAX_CHART_CANDLES, mergeCandles, timeToIndex } from './chartModel';
import { DRAWING_TOOLS, hitDrawing } from './drawings';
import { renderChart } from './renderChart';

const DEFAULT_SPACING = 7;
const RIGHT_GAP = 4;

export default class TradingChart {
  constructor(canvas, options) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.options = options;
    this.events = new AbortController();
    this.touches = new Map();
    this.settingKey = '';
    this.indicators = [];
    this.spacing = DEFAULT_SPACING;
    this.precision = 2;
    this.reset([], '');
    for (const [event, handler] of Object.entries({
      wheel: this.wheel, pointerdown: this.pointerDown, pointermove: this.pointerMove,
      pointerup: this.pointerUp, pointercancel: this.pointerCancel, pointerleave: this.pointerLeave,
      keydown: this.keyDown, dblclick: this.doubleClick,
    })) canvas.addEventListener(event, handler.bind(this), { passive: false, signal: this.events.signal });
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(canvas);
    window.addEventListener('resize', () => this.resize(), { signal: this.events.signal });
    this.resize();
  }

  destroy() {
    this.events.abort(); this.observer.disconnect(); cancelAnimationFrame(this.frame);
  }

  resize() {
    const width = this.canvas.clientWidth, height = this.canvas.clientHeight;
    if (!width || !height) return;
    const ratio = window.devicePixelRatio || 1;
    if (width === this.width && height === this.height && ratio === this.ratio) return;
    this.width = width; this.height = height; this.ratio = ratio;
    this.canvas.width = Math.round(width * ratio); this.canvas.height = Math.round(height * ratio);
    this.ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    this.invalidate();
  }

  configure({ palette, kind, log, indicators, tool, snap, precision }) {
    if (this.log !== log) this.priceRange = null;
    Object.assign(this, { palette, kind, log, snap, precision });
    if (this.tool !== tool) this.pending = null;
    this.tool = tool;
    this.indicators = indicators.filter(({ visible }) => visible);
    const key = JSON.stringify(this.indicators.map(({ id, type, period, source }) => [id, type, period, source]));
    if (this.settingKey !== key) {
      this.settingKey = key;
      this.studies = calculateIndicators(this.rows, this.indicators, {});
    }
    this.invalidate();
  }

  reset(drawings, interval) {
    this.rows = []; this.drawings = drawings; this.undoStack = [];
    this.interval = interval;
    this.studies = {}; this.drag = null; this.pinch = null; this.touches.clear();
    this.pending = null; this.selected = null; this.preview = null;
    this.hover = null; this.quote = null; this.priceRange = null;
    this.right = 0; this.follow = true; this.requestedBefore = undefined;
    this.lastReadout = null;
    this.options.onFollow(true);
    this.options.onReadout(null);
    this.invalidate();
  }

  updateQuote(quote) {
    this.quote = { price: Number(quote.price), time: Date.parse(quote.timestamp) / 1000 };
    this.invalidate();
  }

  latestPrice() {
    const last = this.rows.at(-1), quote = this.quote;
    return quote && (!last || quote.time >= last.time) ? quote.price : last?.close;
  }

  setHistory(incoming) {
    if (!incoming.length) return;
    const anchor = indexToTime(this.rows, this.right);
    this.rows = mergeCandles(this.rows, incoming);
    this.right = this.follow || anchor === undefined ? this.liveEdge() : timeToIndex(this.rows, anchor);
    this.studies = calculateIndicators(this.rows, this.indicators, {});
    this.invalidate();
  }

  updateCandle(row) {
    const last = this.rows.at(-1);
    const index = !last || row.time > last.time ? this.rows.length : row.time === last.time ? this.rows.length - 1 : candleIndex(this.rows, row.time);
    const prior = this.rows[index];
    if (prior && (prior.time !== row.time || (row.revision ?? 0) < (prior.revision ?? 0))) return;
    this.rows[index] = { ...prior, ...row };
    let recalcFrom = index;
    if (this.rows.length > MAX_CHART_CANDLES) {
      const overflow = this.rows.length - MAX_CHART_CANDLES;
      this.rows.splice(0, overflow);
      this.right = Math.max(0, this.right - overflow);
      recalcFrom = 0;
    }
    if (this.follow) this.right = this.liveEdge();
    this.studies = calculateIndicators(this.rows, this.indicators, recalcFrom ? this.studies : {}, recalcFrom);
    this.invalidate();
  }

  invalidate() {
    if (this.frame || !this.ctx || !this.width || !this.palette) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = null;
      const anchor = this.hover && this.pointAnchor(this.hover);
      this.preview = this.pending && anchor ? { type: this.tool, points: [this.pending, anchor] } : null;
      this.layout = renderChart(this.ctx, this);
      const hovered = this.hover && this.inPlot(this.hover) ? Math.round(this.layout.index(this.hover.x)) : -1;
      const index = this.rows[hovered] ? hovered : this.rows.length - 1;
      const row = this.rows[index];
      if (!row) {
        if (this.lastReadout !== null) {
          this.lastReadout = null;
          this.options.onReadout(null);
        }
        return;
      }
      // Fast scalar signature avoids 60 FPS JSON.stringify allocation on every crosshair move.
      const sig = `${index}|${row.time}|${row.open}|${row.high}|${row.low}|${row.close}|${row.volume}|${this.layout.price.bottom}|${this.indicators.length}`;
      if (sig !== this.lastReadout) {
        this.lastReadout = sig;
        const values = Object.fromEntries(this.indicators.map(({ id, type }) =>
          [id, type === 'volume' ? [row.volume] : this.studies[id]?.[index]?.lines ?? []]));
        const panes = this.layout.panes.map(({ indicator, bounds }) => ({ id: indicator.id, top: bounds.top }));
        this.options.onReadout({ row, values, panes, priceBottom: this.layout.price.bottom });
      }
    });
  }

  liveEdge() { return this.rows.length - 1 + RIGHT_GAP; }

  setFollow(value) {
    if (value === this.follow) return;
    this.follow = value; this.options.onFollow(value);
  }

  jumpToLive() {
    this.right = this.liveEdge(); this.setFollow(true); this.invalidate();
  }

  resetView() {
    this.priceRange = null; this.spacing = DEFAULT_SPACING; this.jumpToLive();
  }

  setRight(value) {
    if (!this.rows.length || !this.layout) return;
    const edge = this.liveEdge(), visible = this.layout.width / this.spacing;
    this.right = clamp(value, Math.min(edge, visible * .55), Math.max(edge, this.rows.length - 1 + visible * .6));
    this.setFollow(Math.abs(this.right - edge) < .35);
    if (this.right - visible < 12 && this.requestedBefore !== this.rows[0].time && this.options.loadOlder()) {
      this.requestedBefore = this.rows[0].time;
    }
    this.invalidate();
  }

  zoom(factor, x) {
    const width = this.layout.width, anchor = this.right - (width - x) / this.spacing;
    this.spacing = clamp(this.spacing * factor, 2, 42);
    this.setRight(anchor + (width - x) / this.spacing);
  }

  saveImage() {
    this.canvas.toBlob((image) => {
      if (!image) return;
      const url = URL.createObjectURL(image), link = document.createElement('a');
      link.href = url; link.download = `${this.options.name()}-${this.interval}.png`; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  point(event) {
    const rect = this.canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  inPlot(point) {
    return this.layout && point.x >= 0 && point.x < this.layout.width && point.y >= 0 && point.y < this.layout.height;
  }

  pointAnchor(point, snap = this.snap) {
    if (!this.layout || !this.rows.length || !point || point.y > this.layout.price.bottom) return null;
    const index = this.layout.index(point.x), nearest = this.rows[Math.round(index)];
    let price = this.layout.price.value(point.y);
    if (snap && nearest) price = ['open', 'high', 'low', 'close'].reduce((closest, key) =>
      Math.abs(nearest[key] - price) < Math.abs(closest - price) ? nearest[key] : closest, nearest.close);
    return { time: snap && nearest ? nearest.time : indexToTime(this.rows, index), price };
  }

  changeDrawings(next, previous = this.drawings) {
    this.undoStack.push(previous);
    if (this.undoStack.length > 30) this.undoStack.shift();
    this.drawings = next; this.options.onDrawings(next); this.invalidate();
  }

  undo() {
    if (!this.undoStack.length) return;
    this.drawings = this.undoStack.pop(); this.selected = null;
    this.options.onDrawings(this.drawings); this.invalidate();
  }

  deleteSelected() {
    if (!this.selected) return;
    this.changeDrawings(this.drawings.filter(({ id }) => id !== this.selected)); this.selected = null;
  }

  clearDrawings() {
    if (this.drawings.length) this.changeDrawings([]);
    this.pending = null; this.selected = null; this.invalidate();
  }

  cancelTool() {
    this.pending = null; this.selected = null; this.options.onTool('cursor'); this.invalidate();
  }

  wheel(event) {
    if (!this.layout || !this.rows.length) return;
    event.preventDefault();
    const { x } = this.point(event);
    if (event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)) this.setRight(this.right + (event.deltaX || event.deltaY) / this.spacing);
    else this.zoom(Math.exp(-clamp(event.deltaY, -130, 130) * .004), clamp(x, 0, this.layout.width));
  }

  pointerDown(event) {
    if (event.button !== 0 || !this.layout || !this.rows.length) return;
    this.canvas.focus({ preventScroll: true });
    const point = this.point(event);
    this.canvas.setPointerCapture(event.pointerId);
    if (event.pointerType === 'touch') {
      this.touches.set(event.pointerId, point);
      if (this.touches.size === 2) {
        if (this.drag?.previous) this.drawings = this.drag.previous;
        this.pinch = this.pinchPosition(); this.drag = null; this.hover = null; this.invalidate(); return;
      }
    }
    const hit = this.tool === 'cursor' && point.y < this.layout.price.bottom && this.inPlot(point) ? hitDrawing(this.drawings, this.layout, point) : null;
    if (hit) this.selected = hit.drawing.id;
    else if (this.tool === 'cursor') this.selected = null;
    const scale = point.x >= this.layout.width && point.y < this.layout.price.bottom ? this.layout.price : null;
    this.drag = { pointer: event.pointerId, start: point, right: this.right, scale, hit, previous: hit ? this.drawings : null,
      timeScale: point.x < this.layout.width && point.y >= this.layout.height, spacing: this.spacing, follow: this.follow, moved: false };
    this.invalidate();
  }

  pinchPosition() {
    const [a, b] = this.touches.values();
    return { distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)), x: (a.x + b.x) / 2 };
  }

  pointerMove(event) {
    if (!this.layout) return;
    const point = this.point(event);
    if (this.touches.has(event.pointerId)) this.touches.set(event.pointerId, point);
    if (this.pinch) {
      const next = this.pinchPosition();
      this.zoom(next.distance / this.pinch.distance, this.pinch.x);
      this.setRight(this.right + (this.pinch.x - next.x) / this.spacing);
      this.pinch = next; return;
    }
    this.hover = point;
    const drag = this.drag;
    this.canvas.style.cursor = drag?.timeScale || point.x < this.layout.width && point.y >= this.layout.height ? 'ew-resize'
      : drag?.scale || point.x >= this.layout.width && point.y < this.layout.price.bottom ? 'ns-resize' : '';
    if (drag?.pointer === event.pointerId && Math.hypot(drag.start.x - point.x, drag.start.y - point.y) > 3) {
      drag.moved = true;
      const dx = point.x - drag.start.x, dy = point.y - drag.start.y;
      if (drag.scale) {
        const { min, max, log } = drag.scale;
        const center = (min + max) / 2, half = (max - min) / 2 * Math.exp(clamp(dy / 90, -4, 4));
        const values = [center - half, center + half];
        this.priceRange = { log, values: log ? values.map(Math.exp) : values };
      } else if (drag.timeScale) {
        this.spacing = clamp(drag.spacing * Math.exp(dx / 120), 2, 42);
        const anchorOffset = (this.layout.width - drag.start.x) * (1 / this.spacing - 1 / drag.spacing);
        this.setRight(drag.follow ? this.liveEdge() : drag.right + anchorOffset);
      } else if (drag.hit) {
        const { drawing, anchor } = drag.hit;
        const points = drawing.points.map((value, i) => {
          if (anchor >= 0 && i !== anchor) return value;
          return this.pointAnchor({ x: this.layout.xAtTime(value.time) + dx, y: this.layout.price.y(value.price) + dy }, anchor >= 0 && this.snap) ?? value;
        });
        this.drawings = drag.previous.map((item) => item.id === drawing.id ? { ...drawing, points } : item);
      } else this.setRight(drag.right - dx / this.spacing);
    }
    this.invalidate();
  }

  pointerUp(event) {
    this.touches.delete(event.pointerId); this.pinch = null;
    const drag = this.drag;
    if (drag?.pointer !== event.pointerId) return;
    this.drag = null;
    if (drag.moved) {
      if (drag.hit) this.changeDrawings(this.drawings, drag.previous);
      return;
    }
    const point = this.point(event);
    if (!this.inPlot(point) || point.y >= this.layout.price.bottom) return;
    if ((event.ctrlKey || event.metaKey) && this.tool === 'cursor') {
      this.options.onPrice(this.layout.price.value(point.y)); return;
    }
    const tool = DRAWING_TOOLS[this.tool];
    if (!tool) return;
    const anchor = this.pointAnchor(point);
    if (tool.points === 2 && !this.pending) this.pending = anchor;
    else {
      const drawing = { id: `${Date.now()}-${Math.random()}`, type: this.tool, points: this.pending ? [this.pending, anchor] : [anchor] };
      this.pending = null; this.selected = drawing.id;
      this.changeDrawings([...this.drawings, drawing]); this.options.onTool('cursor');
    }
    this.invalidate();
  }

  pointerCancel() {
    if (this.drag?.previous) this.drawings = this.drag.previous;
    this.drag = null; this.pinch = null; this.touches.clear(); this.pointerLeave();
  }

  pointerLeave() { this.hover = null; this.canvas.style.cursor = ''; this.invalidate(); }

  doubleClick(event) {
    if (!this.layout || this.tool !== 'cursor') return;
    const { x, y } = this.point(event);
    if (x < this.layout.width && y >= this.layout.height) {
      this.spacing = DEFAULT_SPACING; this.jumpToLive();
    } else if (x >= this.layout.width && y < this.layout.price.bottom) {
      this.priceRange = null; this.invalidate();
    }
  }

  keyDown(event) {
    if (!this.layout || !this.rows.length) return;
    const key = event.key;
    if (key === 'Escape' && (this.tool !== 'cursor' || this.selected)) this.cancelTool();
    else if (key === 'Delete' || key === 'Backspace') this.deleteSelected();
    else if (key.toLowerCase() === 'z' && (event.ctrlKey || event.metaKey)) this.undo();
    else if (key === 'ArrowLeft' || key === 'ArrowRight') this.setRight(this.right + (key === 'ArrowLeft' ? -8 : 8));
    else if (key === '+' || key === '=') this.zoom(1.2, this.layout.width * .65);
    else if (key === '-') this.zoom(1 / 1.2, this.layout.width * .65);
    else if (key === 'End') this.jumpToLive();
    else return;
    event.preventDefault();
  }
}
