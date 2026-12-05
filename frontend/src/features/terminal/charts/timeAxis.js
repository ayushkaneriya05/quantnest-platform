import { formatDate, formatDateTime, formatTime } from '@/shared/utils/formatters';
import { clamp, isIntraday } from './chartModel';

const IST_OFFSET = 5.5 * 3600;
const DAY = 86400;
const MINUTE_MARKS = [1, 2, 3, 5, 10, 15, 20, 30, 60, 120, 180, 240, 360, 720, 1440];
const dayNumber = (time) => Math.floor((time + IST_OFFSET) / DAY);
const sessionKey = (bar) => bar.session_open ?? dayNumber(bar.time) * DAY - IST_OFFSET;

function dateMark(time, previous, sessionStart) {
  const date = new Date((time + IST_OFFSET) * 1000);
  const prior = previous === undefined ? date : new Date((previous + IST_OFFSET) * 1000);
  if (date.getUTCFullYear() !== prior.getUTCFullYear()) return { label: formatDate(time * 1000, { year: 'numeric' }), priority: 3 };
  if (date.getUTCMonth() !== prior.getUTCMonth()) return { label: formatDate(time * 1000, { month: 'short' }), priority: 2 };
  return { label: formatDate(time * 1000, sessionStart ? { day: 'numeric' } : { day: 'numeric', month: 'short' }),
    priority: sessionStart ? 1 : 0 };
}

export function timeMarks(rows, interval, layout, measure) {
  const intraday = isIntraday(interval);
  const minutes = Number.parseInt(interval, 10) * (interval.endsWith('H') ? 60 : 1);
  const step = MINUTE_MARKS.find((value) => value >= 56 * minutes / layout.spacing) ?? 1440;
  const timeBucket = (time) => Math.floor((time + IST_OFFSET) / (60 * step));
  const candidates = [];
  for (let index = layout.start; index < layout.end; index++) {
    const x = Math.round(layout.x(index)) + .5;
    if (x < 0 || x > layout.width) continue;
    const bar = rows[index], previous = rows[index - 1];
    let mark;
    if (intraday) {
      const session = sessionKey(bar), prior = previous && sessionKey(previous);
      if (previous ? session !== prior : bar.time === session) mark = dateMark(session, prior, true);
      else if (timeBucket(bar.time) !== timeBucket(previous?.time ?? bar.time - minutes * 60)) {
        mark = { label: formatTime(bar.time * 1000), priority: 0 };
      }
    } else {
      mark = dateMark(bar.time, previous?.time, false);
    }
    if (!mark) continue;
    const { label, priority } = mark;
    const width = measure(label);
    const left = clamp(x - width / 2, 4, Math.max(4, layout.width - width - 4));
    candidates.push({ x, label, left, right: left + width, priority });
  }
  const marks = [];
  candidates.sort((a, b) => b.priority - a.priority);
  for (const mark of candidates) {
    if (!marks.some(({ left, right }) => mark.left < right + 16 && mark.right > left - 16)) marks.push(mark);
  }
  return marks;
}

export function crosshairTime(time, interval) {
  const date = { weekday: 'short', day: '2-digit', month: 'short', year: '2-digit' };
  return isIntraday(interval)
    ? formatDateTime(time * 1000, { ...date, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
    : formatDate(time * 1000, date);
}
