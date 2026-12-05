export const DRAWING_TOOLS = {
  trend: { label: 'Trend line', points: 2 },
  ray: { label: 'Ray', points: 2 },
  level: { label: 'Horizontal level', points: 1 },
  time: { label: 'Vertical marker', points: 1 },
  box: { label: 'Rectangle', points: 2 },
  fib: { label: 'Fibonacci retracement', points: 2 },
  measure: { label: 'Measure range', points: 2 },
};

export function drawingGeometry(drawing, layout) {
  const anchors = drawing.points.map((point) => ({ x: layout.xAtTime(point.time), y: layout.price.y(point.price) }));
  const [a, b] = anchors;
  const line = (x1, y1, x2, y2, label) => ({ x1, y1, x2, y2, label });
  let lines = [], box;
  if (drawing.type === 'level') lines = [line(0, a.y, layout.width, a.y, layout.formatPrice(drawing.points[0].price))];
  else if (drawing.type === 'time') lines = [line(a.x, 0, a.x, layout.price.bottom)];
  else if (b && drawing.type === 'ray') {
    const edge = b.x >= a.x ? Math.max(layout.width, b.x) : Math.min(0, b.x);
    lines = [b.x === a.x ? line(a.x, a.y, a.x, b.y > a.y ? layout.price.bottom : 0)
      : line(a.x, a.y, edge, a.y + (b.y - a.y) * (edge - a.x) / (b.x - a.x))];
  } else if (b && drawing.type === 'fib') {
    const [from, to] = drawing.points;
    lines = [0, 23.6, 38.2, 50, 61.8, 78.6, 100].map((percent) => {
      const price = from.price + percent / 100 * (to.price - from.price), y = layout.price.y(price);
      return line(a.x, y, b.x, y, `${percent}% · ${layout.formatPrice(price)}`);
    });
  } else if (b && ['box', 'measure'].includes(drawing.type)) {
    box = { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) };
    lines = [line(a.x, a.y, b.x, a.y), line(a.x, a.y, a.x, b.y),
      line(b.x, a.y, b.x, b.y), line(a.x, b.y, b.x, b.y)];
    if (drawing.type === 'measure') {
      const delta = drawing.points[1].price - drawing.points[0].price;
      const change = delta / drawing.points[0].price * 100;
      const bars = Math.abs(Math.round((b.x - a.x) / layout.spacing));
      lines[0].label = `${layout.formatPrice(delta)} (${layout.formatPrice(change)}%) · ${bars} bars`;
    }
  } else if (b) lines = [line(a.x, a.y, b.x, b.y)];
  return { anchors, lines, box };
}

export function hitDrawing(drawings, layout, point) {
  const near = (a) => Math.hypot(point.x - a.x, point.y - a.y) <= 9;
  for (let i = drawings.length - 1; i >= 0; i--) {
    const drawing = drawings[i], { anchors, lines, box } = drawingGeometry(drawing, layout);
    const anchor = anchors.findIndex(near);
    if (anchor >= 0) return { drawing, anchor };
    if (box && point.x >= box.x && point.x <= box.x + box.w && point.y >= box.y && point.y <= box.y + box.h)
      return { drawing, anchor: -1 };
    for (const { x1, y1, x2, y2 } of lines) {
      const dx = x2 - x1, dy = y2 - y1;
      const t = Math.max(0, Math.min(1, ((point.x - x1) * dx + (point.y - y1) * dy) / (dx ** 2 + dy ** 2 || 1)));
      if (near({ x: x1 + t * dx, y: y1 + t * dy })) return { drawing, anchor: -1 };
    }
  }
  return null;
}
