import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import PropTypes from 'prop-types';
import { useSelector } from 'react-redux';
import {
  ArrowDownToLine, CandlestickChart, ChevronDown, ChevronsLeft, ChevronsRight, Crosshair, Expand, Globe2,
  Layers, ListFilter, Magnet, Minimize, Minus, MoveUpRight, MoveVertical, Ruler, Scan, Square, TrendingUp, Trash2, Undo2,
} from 'lucide-react';
import RefreshButton from '@/shared/components/RefreshButton';
import { GlobalLoader } from '@/shared/components/ui/global-loader';
import { Button } from '@/shared/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/shared/components/ui/popover';
import { TooltipHint } from '@/shared/components/ui/tooltip';
import { useEnums } from '@/shared/context/EnumsContext';
import { useTheme } from '@/shared/context/theme';
import { getChartPalette } from '@/shared/lib/chartTheme';
import { formatNumber } from '@/shared/utils/formatters';
import useRealtimeCandles from '../hooks/useRealtimeCandles';
import { DRAWING_TOOLS } from '../charts/drawings';
import { INDICATOR_BY_TYPE, indicatorHistoryDepth, isIntraday, normalizeIndicators } from '../charts/chartModel';
import TradingChart from '../charts/TradingChart';
import { IndicatorLegend, IndicatorLibrary } from './ChartIndicators';
import '../charts/chart.css';

const tools = { cursor: Crosshair, trend: TrendingUp, ray: MoveUpRight, level: Minus,
  time: MoveVertical, box: Square, fib: ListFilter, measure: Ruler };
const chartTypes = { candles: 'Candlesticks', bars: 'OHLC bars', line: 'Line', area: 'Area' };
const INDICATOR_KEY = 'terminal.chartIndicators';

function readSetting(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch { return fallback; }
}

function saveSetting(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); }
  catch { /* The workspace remains usable with browser storage disabled. */ }
}

function loadDrawings(key) {
  const stored = readSetting(key, []);
  return Array.isArray(stored) ? stored.filter((item) => item && Array.isArray(item.points) && DRAWING_TOOLS[item.type]?.points === item.points.length &&
    item.points.every((point) => Number.isFinite(point?.time) && Number.isFinite(point?.price))) : [];
}

function IconButton({ icon: Icon, label, onClick, active, disabled }) {
  return <TooltipHint content={label}><Button type="button" variant="ghost" size="icon" className="terminal-chart-icon"
    aria-label={label} aria-pressed={active} disabled={disabled} onClick={onClick}><Icon size={15} /></Button></TooltipHint>;
}
IconButton.propTypes = { icon: PropTypes.elementType.isRequired, label: PropTypes.string.isRequired, onClick: PropTypes.func,
  active: PropTypes.bool, disabled: PropTypes.bool };

function ChartMenu({ label, icon: Icon, text, children }) {
  const [open, setOpen] = useState(false);
  return <Popover open={open} onOpenChange={setOpen}><PopoverTrigger asChild><Button type="button" aria-label={label} size="sm" variant="ghost" className="terminal-chart-menu">
    {Icon && <Icon size={14} />}{text}<ChevronDown size={11} className="opacity-60" />
  </Button></PopoverTrigger><PopoverContent align="start" className="w-auto min-w-32 p-1.5"
    onClick={(event) => { if (event.target.closest('[data-chart-choice]')) setOpen(false); }}>{children}</PopoverContent></Popover>;
}
ChartMenu.propTypes = { label: PropTypes.string.isRequired, icon: PropTypes.elementType, text: PropTypes.node, children: PropTypes.node.isRequired };

function ChartReadoutOverlay({ subscribeReadout, overlays, indicators, showLegend, onToggleLegend, onChangeIndicators }) {
  const [readout, setReadout] = useState(null);
  useEffect(() => subscribeReadout(setReadout), [subscribeReadout]);
  if (!readout) return null;
  return (
    <>
      <div className="terminal-chart-legend" style={{ maxHeight: readout.priceBottom }}>
        <div className="terminal-chart-readout" aria-label="Candle values">
          {['open', 'high', 'low', 'close'].map((key) => <span key={key}><b>{key[0].toUpperCase()}</b> {formatNumber(readout.row[key])}</span>)}
          {overlays.length > 0 && <Button type="button" variant="ghost" size="icon" className="terminal-chart-legend-action"
            aria-label={showLegend ? 'Collapse overlay legends' : 'Expand overlay legends'} aria-expanded={showLegend}
            title={showLegend ? 'Collapse overlay legends' : 'Expand overlay legends'}
            onClick={onToggleLegend}><Layers size={12} /></Button>}
        </div>
        {showLegend && overlays.map((study) => <IndicatorLegend key={study.id} study={study} values={readout.values[study.id]} onChange={onChangeIndicators} />)}
      </div>
      {readout.panes.map(({ id, top }) => {
        const study = indicators.find((row) => row.id === id);
        return study?.visible && <div key={id} className="terminal-chart-pane-legend" style={{ top }}>
          <IndicatorLegend study={study} values={readout.values[id]} onChange={onChangeIndicators} />
        </div>;
      })}
    </>
  );
}
ChartReadoutOverlay.propTypes = {
  subscribeReadout: PropTypes.func.isRequired,
  overlays: PropTypes.array.isRequired,
  indicators: PropTypes.array.isRequired,
  showLegend: PropTypes.bool.isRequired,
  onToggleLegend: PropTypes.func.isRequired,
  onChangeIndicators: PropTypes.func.isRequired,
};

export default function ChartView({ symbol, instrument, onBuyClick, onSellClick, onSessionChange, onPriceSelect, className = '' }) {
  const { enums, values } = useEnums(), { resolvedTheme } = useTheme();
  const userId = useSelector((state) => state.auth.user?.id);
  const [interval, setInterval] = useState(() => {
    const saved = localStorage.getItem('terminal.interval');
    return enums.ChartTimeframe.some(({ value }) => value === saved) ? saved : values.ChartTimeframe.M1;
  });
  const [kind, setKind] = useState(() => {
    const saved = localStorage.getItem('terminal.chartType');
    return Object.hasOwn(chartTypes, saved) ? saved : 'candles';
  });
  const [indicators, setIndicators] = useState(() => normalizeIndicators(readSetting(INDICATOR_KEY, { volume: true })));
  const [showLegend, setShowLegend] = useState(true);
  const [tool, setTool] = useState('cursor'), [snap, setSnap] = useState(false);
  const [log, setLog] = useState(false), [expanded, setExpanded] = useState(false), [follow, setFollow] = useState(true);
  const [hasData, setHasData] = useState(false);
  const readoutListenerRef = useRef(null), latestReadoutRef = useRef(null);
  const subscribeReadout = useCallback((listener) => {
    readoutListenerRef.current = listener;
    listener(latestReadoutRef.current);
    return () => { if (readoutListenerRef.current === listener) readoutListenerRef.current = null; };
  }, []);
  const pushReadout = useCallback((next) => {
    latestReadoutRef.current = next;
    readoutListenerRef.current?.(next);
    setHasData((prev) => (prev === Boolean(next) ? prev : Boolean(next)));
  }, []);
  const toggleLegend = useCallback(() => setShowLegend((value) => !value), []);
  const canvas = useRef(null), priceNode = useRef(null), chart = useRef(null), latest = useRef({});
  const dataKey = JSON.stringify([symbol, interval]);
  const drawingKey = `terminal.drawings:${userId ?? 'local'}:${symbol ?? ''}`;
  const tickDecimals = String(instrument?.tick_size ?? '').split('.')[1]?.replace(/0+$/, '').length ?? 0;
  const precision = Math.max(2, Math.min(8, tickDecimals));
  const intraday = isIntraday(interval);
  const showVwap = intraday && indicators.some(({ type, visible }) => type === 'vwap' && visible);
  const overlays = indicators.filter(({ type }) => !INDICATOR_BY_TYPE[type].pane && (intraday || !INDICATOR_BY_TYPE[type].intraday));
  const updatePrice = useCallback(() => {
    const price = chart.current?.latestPrice();
    if (priceNode.current && Number.isFinite(price)) priceNode.current.textContent = formatNumber(price);
  }, []);
  const onCandle = useCallback((candle, key) => {
    if (latest.current.dataKey !== key) return;
    chart.current?.updateCandle(candle);
    updatePrice();
  }, [updatePrice]);
  const onTick = useCallback((tick, key) => {
    if (latest.current.dataKey !== key || !(tick.price > 0)) return;
    chart.current?.updateQuote(tick);
    updatePrice();
  }, [updatePrice]);
  const data = useRealtimeCandles(symbol, interval, onCandle, onTick, {
    includeSession: showVwap, minimumBars: indicatorHistoryDepth(indicators),
  });
  latest.current = { dataKey, drawingKey, name: symbol, instrument, onPriceSelect,
    older: data.hasMoreHistory && !data.fetchingHistory && !data.isLoadingOlder ? data.loadOlder : null };

  useLayoutEffect(() => {
    const instance = new TradingChart(canvas.current, {
      onReadout: pushReadout, onFollow: setFollow, onTool: setTool, name: () => latest.current.name,
      onDrawings: (drawings) => saveSetting(latest.current.drawingKey, drawings),
      loadOlder: () => {
        if (!latest.current.older) return false;
        latest.current.older(); return true;
      },
      onPrice: (price) => {
        const { instrument, onPriceSelect } = latest.current, step = Number(instrument?.tick_size);
        if (instrument?.orderable && price > 0 && step > 0 && onPriceSelect) {
          setExpanded(false);
          onPriceSelect({ price: Number((Math.round(price / step) * step).toFixed(8)) });
        }
      },
    });
    chart.current = instance;
    return () => { instance.destroy(); chart.current = null; };
  }, [pushReadout]);

  useLayoutEffect(() => {
    chart.current.reset(loadDrawings(drawingKey), interval);
    setTool('cursor');
    if (priceNode.current) priceNode.current.textContent = '—';
  }, [drawingKey, interval]);

  useEffect(() => {
    const palette = getChartPalette(), dark = resolvedTheme === 'dark';
    Object.assign(palette, { accent: dark ? '#eac563' : '#9a670e', crosshair: '#334155', axisStrong: dark ? '#e2e8f0' : '#1e293b' });
    const active = indicators.filter(({ type }) => intraday || !INDICATOR_BY_TYPE[type].intraday);
    chart.current.configure({ palette, kind, log, indicators: active, tool, snap, precision });
  }, [resolvedTheme, kind, log, indicators, intraday, tool, snap, precision]);

  useEffect(() => {
    chart.current.setHistory(data.historicalData);
    updatePrice();
  }, [data.historicalData, drawingKey, updatePrice]);
  useEffect(() => { onSessionChange?.(data.session); }, [onSessionChange, data.session]);
  useEffect(() => { localStorage.setItem('terminal.interval', interval); }, [interval]);
  useEffect(() => { localStorage.setItem('terminal.chartType', kind); }, [kind]);
  useEffect(() => { saveSetting(INDICATOR_KEY, indicators); }, [indicators]);
  useEffect(() => {
    if (!expanded) return undefined;
    const escape = (event) => { if (event.key === 'Escape' && tool === 'cursor' && !event.defaultPrevented) setExpanded(false); };
    window.addEventListener('keydown', escape);
    return () => window.removeEventListener('keydown', escape);
  }, [expanded, tool]);

  const loading = data.status === 'loading' && !data.historicalData.length;
  const busy = loading || data.fetchingHistory || data.isLoadingOlder;
  const quick = ['M1', 'M5', 'M15', 'H1', 'D1'].map((key) => values.ChartTimeframe[key]).filter(Boolean);
  return <section aria-label="Price chart" className={`terminal-chart ${className} ${expanded ? 'terminal-chart-expanded' : ''}`}>
    <header className="terminal-chart-header">
      <h2 title={instrument?.name}>{instrument?.name || 'Select an instrument'}</h2>
      <span className="terminal-chart-exchange">{instrument?.exchange}</span>
      <strong ref={priceNode} className="ml-auto shrink-0 font-mono text-sm tabular-nums">—</strong>
      {data.session && <span className="terminal-chart-session" title={data.session.is_open ? 'Session open' : 'Session closed'}>
        <span aria-hidden="true" className={`size-1.5 rounded-full ${data.session.is_open ? 'bg-success' : 'bg-muted-foreground'}`} />
        {data.session.is_open ? 'Open' : 'Closed'}</span>}
      {instrument?.orderable && <div className={`flex shrink-0 gap-1 ${expanded ? '' : 'xl:hidden'}`}>
        <Button type="button" size="sm" variant="success" className="h-6 px-1.5 text-xs" onClick={() => { setExpanded(false); onBuyClick?.(); }}>Buy</Button>
        <Button type="button" size="sm" variant="outline" className="h-6 px-1.5 text-xs" onClick={() => { setExpanded(false); onSellClick?.(); }}>Sell</Button>
      </div>}
      <IconButton icon={expanded ? Minimize : Expand} label={expanded ? 'Restore chart size' : 'Expand chart'} active={expanded} onClick={() => setExpanded((value) => !value)} />
    </header>
    <div className="terminal-chart-toolbar" aria-label="Chart settings">
      <div className="terminal-chart-intervals">
        {quick.map((value) => <Button key={value} type="button" variant="ghost" size="sm" className="terminal-chart-button"
          aria-pressed={interval === value} onClick={() => setInterval(value)}>{value}</Button>)}
      </div>
      <ChartMenu label="Chart timeframe" text={<span className={quick.includes(interval) ? 'terminal-chart-current-quick' : undefined}>{interval}</span>}>
        <div className="grid w-48 grid-cols-3 gap-0.5">
          {enums.ChartTimeframe.map(({ value, label }) => <Button key={value} type="button" title={label} data-chart-choice
            aria-pressed={interval === value} variant={interval === value ? 'selected' : 'ghost'} size="sm" className="h-7 text-xs"
            onClick={() => setInterval(value)}>{value}</Button>)}
        </div>
      </ChartMenu>
      <ChartMenu label="Chart type" icon={CandlestickChart}>
        <div className="grid gap-0.5">{Object.entries(chartTypes).map(([type, label]) => <Button key={type} type="button" data-chart-choice
          aria-pressed={kind === type} variant={kind === type ? 'selected' : 'ghost'} size="sm" className="h-7 justify-start text-xs"
          onClick={() => setKind(type)}>{label}</Button>)}</div>
      </ChartMenu>
      <ChartMenu label="Chart indicators" text="Indicators" icon={TrendingUp}>
        <IndicatorLibrary indicators={indicators} onChange={setIndicators} intraday={intraday} />
      </ChartMenu>
      <div className="terminal-chart-toolbar-end">
        <Button type="button" variant="ghost" size="sm" className="terminal-chart-button" aria-label="Logarithmic price scale"
          title="Logarithmic price scale" aria-pressed={log} onClick={() => setLog((value) => !value)}>Log</Button>
        <IconButton icon={ArrowDownToLine} label="Download chart image" disabled={!hasData} onClick={() => chart.current.saveImage()} />
      </div>
    </div>
    <div className="terminal-chart-body">
      <div className="terminal-chart-tools" aria-label="Drawing tools">
        {Object.entries(tools).map(([id, icon]) => <IconButton key={id} icon={icon} disabled={!symbol}
          label={DRAWING_TOOLS[id]?.label || 'Crosshair and pan'} active={tool === id} onClick={() => setTool(id)} />)}
        <div className="terminal-chart-tool-divider" />
        <IconButton icon={Magnet} label="Snap drawings to candles" active={snap} disabled={!symbol} onClick={() => setSnap((value) => !value)} />
        <IconButton icon={Undo2} label="Undo drawing change" disabled={!symbol} onClick={() => chart.current.undo()} />
        <ChartMenu label="Remove drawings" icon={Trash2}>
          <Button type="button" data-chart-choice variant="ghost" size="sm" onClick={() => chart.current.deleteSelected()}>Delete selected</Button>
          <Button type="button" data-chart-choice variant="ghost" size="sm" onClick={() => chart.current.clearDrawings()}>Clear drawings</Button>
        </ChartMenu>
      </div>
      <div className="terminal-chart-plot">
        <canvas ref={canvas} tabIndex={0} aria-label={`${instrument?.name || 'Instrument'} ${interval} price chart. Use arrows to pan, plus and minus to zoom.`} />
        <ChartReadoutOverlay
          subscribeReadout={subscribeReadout}
          overlays={overlays}
          indicators={indicators}
          showLegend={showLegend}
          onToggleLegend={toggleLegend}
          onChangeIndicators={setIndicators}
        />
        {loading && <div className="terminal-chart-message"><GlobalLoader text="Loading chart…" fullHeight={false} /></div>}
        {!loading && !hasData && <div className="terminal-chart-message">{!symbol ? 'Choose an instrument from your watchlist.'
          : data.status === 'error' ? 'Chart history is unavailable.' : 'No candles returned for this range.'}</div>}
      </div>
    </div>
    <footer className="terminal-chart-footer">
      <IconButton icon={ChevronsLeft} label="Load older bars" disabled={busy || !data.hasMoreHistory} onClick={data.loadOlder} />
      <IconButton icon={ChevronsRight} label="Jump to latest bar" active={follow} disabled={!symbol} onClick={() => chart.current.jumpToLive()} />
      <IconButton icon={Scan} label="Reset chart view" disabled={!symbol} onClick={() => chart.current.resetView()} />
      {busy && !loading && <GlobalLoader inline text="Loading history…" className="text-[11px]" />}
      {tool !== 'cursor' && !busy && <span className="truncate">{DRAWING_TOOLS[tool].label} · {DRAWING_TOOLS[tool].points === 1 ? 'Choose a point' : 'Choose two points'}</span>}
      {data.error && <span role="alert" title={data.error} className="min-w-0 truncate text-destructive">{data.error}</span>}
      <span className="ml-auto flex shrink-0 items-center gap-1" title="India Standard Time"><Globe2 size={12} /> IST</span>
      <RefreshButton onClick={data.reload} label="Reload chart" disabled={!symbol || data.isLoadingOlder} loading={busy} className="terminal-chart-icon" />
    </footer>
  </section>;
}
ChartView.propTypes = { symbol: PropTypes.string, instrument: PropTypes.object, onBuyClick: PropTypes.func,
  onSellClick: PropTypes.func, onSessionChange: PropTypes.func, onPriceSelect: PropTypes.func, className: PropTypes.string };
