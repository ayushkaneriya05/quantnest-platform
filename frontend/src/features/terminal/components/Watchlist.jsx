import { GlobalLoader } from '@/shared/components/ui/global-loader';
import PropTypes from 'prop-types';
import { useEnums } from '@/shared/context/EnumsContext';
import { memo, useEffect, useMemo, useRef } from 'react';
import { Trash2 } from 'lucide-react';
import { Button } from '@/shared/components/ui/button';
import { OverflowTooltip } from '@/shared/components/ui/tooltip';
import { formatNumber } from '@/shared/utils/formatters';
import { useWebSocket } from '@/shared/hooks/useWebSocket';
import { useQuote } from '@/shared/realtime/quoteStore';
import { useNotifications } from '@/shared/hooks/useNotifications';
import { getApiErrorMessage } from '@/shared/utils/apiErrors';
import InstrumentSearch from './InstrumentSearch';

const WatchlistRow = memo(function WatchlistRow({ item, active, typeLabel, onSelect, onRemove }) {
  const quote = useQuote(item.sym_ticker);
  return (
    <div className={'group flex items-center gap-0.5 border-b border-l-2 border-b-border py-2 pl-2 pr-1 transition-colors last:border-b-0 ' + (active ? 'border-l-brand bg-brand/10' : 'border-l-transparent hover:bg-muted/50')}>
      <Button variant="plain" size="content" type="button" aria-pressed={active} className="block min-w-0 flex-1 text-left" onClick={() => onSelect(item.sym_ticker)}>
        <span className="flex min-w-0 justify-between gap-2 text-xs">
          <strong className="min-w-0 flex-1 font-semibold leading-4"><OverflowTooltip>{item.name}</OverflowTooltip></strong>
          <span className="shrink-0 font-medium tabular-nums">{quote?.price != null ? formatNumber(quote.price) : '—'}</span>
        </span>
        <span className="mt-1 flex justify-between gap-1 text-[11px] text-muted-foreground">
          <span className="truncate">{item.exchange} · {typeLabel}</span>
          <span className={Number(quote?.change_percent) >= 0 ? 'text-success' : 'text-loss'}>
            {quote?.change_percent != null ? formatNumber(quote.change_percent) + '%' : ''}
          </span>
        </span>
      </Button>
      <Button type="button" size="icon" variant="ghost" className="w-7 shrink-0" aria-label={'Remove ' + item.name + ' from watchlist'} onClick={() => onRemove(item.sym_ticker)}>
        <Trash2 className="h-3 w-3" />
      </Button>
    </div>
  );
});
WatchlistRow.propTypes = {
  item: PropTypes.object.isRequired,
  active: PropTypes.bool.isRequired,
  typeLabel: PropTypes.string,
  onSelect: PropTypes.func.isRequired,
  onRemove: PropTypes.func.isRequired,
};

export default function Watchlist({ items = [], loading, activeSymbol, onSymbolSelect, onAddToWatchlist, onRemoveFromWatchlist }) {
  const { enums } = useEnums();
  const { subscribe, isConnected, getLatestPrices } = useWebSocket();
  const { notify } = useNotifications();
  const loadedSymbols = useRef(''), connectedOnce = useRef(false);
  const symbols = useMemo(() => items.map((item) => item.sym_ticker).sort().join('\u001f'), [items]);
  const typeLabels = useMemo(
    () => Object.fromEntries((enums.InstrumentType || []).map((choice) => [choice.value, choice.label])),
    [enums.InstrumentType],
  );
  useEffect(() => {
    const cleanups = (symbols ? symbols.split('\u001f') : []).map((symbol) => subscribe(symbol));
    return () => cleanups.forEach((cleanup) => cleanup());
  }, [symbols, subscribe]);
  useEffect(() => {
    const refresh = symbols !== loadedSymbols.current || (isConnected && connectedOnce.current);
    if (isConnected) connectedOnce.current = true;
    if (!symbols || !refresh) return undefined;
    loadedSymbols.current = symbols;
    let mounted = true;
    getLatestPrices(symbols.split('\u001f')).catch((error) => {
      if (mounted) notify.warning(getApiErrorMessage(error, 'Could not refresh watchlist prices.'));
    });
    return () => { mounted = false; };
  }, [symbols, isConnected, getLatestPrices, notify]);
  return (
    <section className="flex h-full min-h-0 flex-col rounded-xl border border-border bg-card">
      <div className="shrink-0 border-b border-border p-2">
        <InstrumentSearch onAddToWatchlist={onAddToWatchlist} existingWatchlistSymbols={items.map((row) => row.sym_ticker)} />
      </div>
      <div className="scrollbar-thin-theme min-h-0 flex-1 overflow-y-auto">
        {loading ? (
          <p className="p-3 text-sm text-muted-foreground"><GlobalLoader inline text="Loading…" /></p>
        ) : !items.length ? (
          <p className="p-3 text-sm text-muted-foreground">Add an instrument to this watchlist.</p>
        ) : (
          items.map((item) => (
            <WatchlistRow
              key={item.sym_ticker}
              item={item}
              active={activeSymbol === item.sym_ticker}
              typeLabel={typeLabels[item.instrument_type]}
              onSelect={onSymbolSelect}
              onRemove={onRemoveFromWatchlist}
            />
          ))
        )}
      </div>
    </section>
  );
}
Watchlist.propTypes = {
  items: PropTypes.array,
  loading: PropTypes.bool,
  activeSymbol: PropTypes.string,
  onSymbolSelect: PropTypes.func.isRequired,
  onAddToWatchlist: PropTypes.func.isRequired,
  onRemoveFromWatchlist: PropTypes.func.isRequired,
};
