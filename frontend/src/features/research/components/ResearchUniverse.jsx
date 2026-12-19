import { GlobalLoader } from '@/shared/components/ui/global-loader';
import { useEffect, useState } from "react";
import PropTypes from "prop-types";
import { Input } from "@/shared/components/ui/input";
import { Button } from "@/shared/components/ui/button";
import { Badge } from "@/shared/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/components/ui/select";
import { useInstrumentSearch } from "@/shared/hooks/useInstrumentSearch";
import { researchApi } from "@/shared/services/researchApi";

export default function ResearchUniverse({ value, onChange, disabled, stockUniverses }) {
  const [query, setQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [universes, setUniverses] = useState([]);
  const [loadingUniverses, setLoadingUniverses] = useState(false);
  const [universeError, setUniverseError] = useState("");
  const source = value.watchlist_id ? "watchlist" : value.strategy_id ? "strategy" : value.source || "manual";
  const { results: instruments, loading, error } = useInstrumentSearch(query,
    stockUniverses ? { instrument_type: "STOCK" } : {}, searchOpen && !disabled && source === "manual");
  const selected = value.instruments || [];

  useEffect(() => {
    if (source !== "index" || universes.length > 0) return;
    let active = true;
    setLoadingUniverses(true);
    setUniverseError("");
    researchApi
      .universes()
      .then(({ data }) => {
        if (active) setUniverses(data?.universes || []);
      })
      .catch(() => { if (active) setUniverseError("Could not load curated stock lists."); })
      .finally(() => {
        if (active) setLoadingUniverses(false);
      });
    return () => {
      active = false;
    };
  }, [source, universes.length]);

  return <div className="space-y-2">
    <Select disabled={disabled} value={source} onValueChange={(nextSource) => onChange({
      source: nextSource, index_key: "", strategy_id: null, watchlist_id: null, instruments: [],
      stock_universe: nextSource === "catalog" ? stockUniverses?.[0]?.key : null,
    })}>
      <SelectTrigger aria-label="Research instrument source"><SelectValue /></SelectTrigger>
      <SelectContent>
        {stockUniverses?.length > 0 && <SelectItem value="catalog">Exchange stock universe</SelectItem>}
        <SelectItem value="index">Curated stock lists</SelectItem>
        <SelectItem value="manual">Select instruments manually</SelectItem>
        <SelectItem value="watchlist">Terminal watchlist</SelectItem>
        <SelectItem value="strategy">Saved strategy</SelectItem>
      </SelectContent>
    </Select>
    {source === "catalog" && stockUniverses?.length > 0 && <div className="space-y-1">
      <Select disabled={disabled} value={value.stock_universe || ""}
        onValueChange={(key) => onChange({ ...value, stock_universe: key })}>
        <SelectTrigger aria-label="Exchange stock universe"><SelectValue placeholder="Choose an exchange" /></SelectTrigger>
        <SelectContent>{stockUniverses.map(({ key, label }) => <SelectItem key={key} value={key}>{label}</SelectItem>)}</SelectContent>
      </Select>
      <p className="text-xs text-muted-foreground">Exchange-wide scans use stored candles. Lists can fetch missing history.</p>
    </div>}
    {source === "index" && (
      <div className="space-y-2">
        <Select
          disabled={disabled || loadingUniverses}
          value={value.index_key || ""}
          onValueChange={(key) => {
            const match = universes.find((u) => u.key === key);
            onChange({
              ...value,
              source: "index",
              index_key: key,
              instruments: match?.instruments || [],
            });
          }}
        >
          <SelectTrigger aria-label="Built-in index universe">
            <SelectValue placeholder={loadingUniverses ? "Loading index universes..." : "Choose an index universe"} />
          </SelectTrigger>
          <SelectContent>
            {universes.map((u) => (
              <SelectItem key={u.key} value={u.key}>
                {u.label} ({u.count} stocks)
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {universeError && <p role="alert" className="text-xs text-loss">{universeError}</p>}
        {selected.length > 0 && (
          <p className="text-xs text-muted-foreground">
            Loaded {selected.length} instruments from universe.
          </p>
        )}
      </div>
    )}
    {source === "watchlist" && <Select resource="terminal-watchlists" disabled={disabled} value={String(value.watchlist_id || "")}
      onValueChange={(id, option) => onChange({ ...value, watchlist_id: Number(id), watchlist_name: option.name, instruments: [] })}>
      <SelectTrigger aria-label="Terminal watchlist"><SelectValue placeholder="Choose a terminal watchlist" /></SelectTrigger>
      <SelectContent searchPlaceholder="Search terminal watchlists" />
    </Select>}
    {source === "strategy" && <Select resource="strategies" disabled={disabled} value={String(value.strategy_id || "")}
      onValueChange={(id, option) => onChange({ ...value, strategy_id: Number(id), instruments: [] }, option.timeframe)}>
      <SelectTrigger aria-label="Strategy"><SelectValue placeholder="Choose a strategy" /></SelectTrigger>
      <SelectContent searchPlaceholder="Search strategies" />
    </Select>}
    {source === "manual" && <div className="space-y-3" onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setSearchOpen(false); }}>
      <Input aria-label="Search catalog instruments" placeholder={stockUniverses ? "Search stock names or symbols…" : "Search stocks, indices, futures or options…"} value={query} disabled={disabled}
        onFocus={() => setSearchOpen(true)} onChange={(event) => { setQuery(event.target.value); setSearchOpen(true); }}
        onKeyDown={(event) => { if (event.key === "Escape") setSearchOpen(false); }} />
      {loading && <p className="text-xs text-muted-foreground"><GlobalLoader inline text="Loading instruments…" /></p>}
      {error && <p role="alert" className="text-sm text-loss">{error}</p>}
      {instruments.length > 0 && <div className="scrollbar-thin-theme max-h-52 overflow-y-auto rounded-lg border border-border divide-y divide-border">
        {instruments.map((item) => <Button key={item.id} variant="ghost" className="w-full justify-start" disabled={disabled || selected.some((value) => value.id === item.id)} onClick={() => { onChange({ ...value, instruments: [...selected, item] }); setQuery(""); setSearchOpen(false); }}>{item.name || item.symbol} · {item.sym_ticker}</Button>)}
      </div>}
      <div className="flex flex-wrap gap-2">{selected.map((item) => <Badge key={item.id} variant="outline"><Button variant="ghost" type="button" className="h-auto p-0 text-xs" disabled={disabled} aria-label={`Remove ${item.symbol}`} onClick={() => onChange({ ...value, instruments: selected.filter((value) => value.id !== item.id) })}>{item.symbol} ×</Button></Badge>)}</div>
    </div>}
    {!stockUniverses && <p className="text-xs text-muted-foreground">Supported catalog instruments · calculations use completed candles.</p>}
  </div>;
}
ResearchUniverse.propTypes = { value: PropTypes.object.isRequired, onChange: PropTypes.func.isRequired, disabled: PropTypes.bool, stockUniverses: PropTypes.array };
