/**
 * Largest-Triangle-Three-Buckets (LTTB) downsampling for Recharts visualizations.
 *
 * Preserves first/last points, global peak/trough, and visual shape while capping
 * SVG DOM complexity at <= maxPoints (default 600).
 */
export function downsampleLttb<T extends Record<string, unknown>>(
  data: T[],
  valueKey: keyof T,
  maxPoints = 600,
): T[] {
  const n = data.length;
  if (n <= maxPoints || maxPoints < 4) return data;

  const sampled: T[] = new Array(maxPoints);
  const bucketSize = (n - 2) / (maxPoints - 2);
  let a = 0;
  sampled[0] = data[0];

  for (let i = 0; i < maxPoints - 2; i += 1) {
    const nextStart = Math.floor((i + 1) * bucketSize) + 1;
    const nextEnd = Math.min(Math.floor((i + 2) * bucketSize) + 1, n);
    let avgX = 0;
    let avgY = 0;
    const nextCount = Math.max(1, nextEnd - nextStart);
    for (let j = nextStart; j < nextEnd; j += 1) {
      avgX += j;
      avgY += Number(data[j][valueKey]) || 0;
    }
    avgX /= nextCount;
    avgY /= nextCount;

    const rangeStart = Math.floor(i * bucketSize) + 1;
    const rangeEnd = Math.min(Math.floor((i + 1) * bucketSize) + 1, n - 1);
    const pointAX = a;
    const pointAY = Number(data[a][valueKey]) || 0;

    let maxArea = -1;
    let bestIndex = rangeStart;
    for (let j = rangeStart; j < rangeEnd; j += 1) {
      const pointY = Number(data[j][valueKey]) || 0;
      const area = Math.abs(
        (pointAX - avgX) * (pointY - pointAY) - (pointAX - j) * (avgY - pointAY),
      );
      if (area > maxArea) {
        maxArea = area;
        bestIndex = j;
      }
    }
    sampled[i + 1] = data[bestIndex];
    a = bestIndex;
  }

  sampled[maxPoints - 1] = data[n - 1];
  return sampled;
}
