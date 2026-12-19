/**
 * High-frequency external market quote store outside Redux.
 *
 * Uses `useSyncExternalStore` + `requestAnimationFrame` coalescing and LRU
 * eviction so only components subscribed to a changed symbol re-render.
 */
import { useMemo, useRef, useSyncExternalStore } from "react";
import type { QuoteTick } from "@/shared/schemas/api";
import { isNewerQuote, isObservedQuote, normalizeMarketSymbol } from "@/shared/utils/marketData";

type Listener = () => void;

const MAX_CACHED_SYMBOLS = 2000;

class QuoteStore {
  private quotes = new Map<string, QuoteTick>();
  private symbolListeners = new Map<string, Set<Listener>>();
  private globalListeners = new Set<Listener>();
  private dirtySymbols = new Set<string>();
  private rafHandle: number | null = null;
  private version = 0;
  private snapshotCache: Record<string, QuoteTick> = {};
  private snapshotVersion = -1;

  private normalize(symbol?: string | null): string | null {
    if (!symbol) return null;
    try {
      return normalizeMarketSymbol(symbol);
    } catch {
      return symbol.trim().toUpperCase() || null;
    }
  }

  private scheduleFlush(): void {
    if (this.rafHandle !== null) return;
    if (typeof requestAnimationFrame === "function") {
      this.rafHandle = requestAnimationFrame(() => {
        this.rafHandle = null;
        this.flush();
      });
    } else {
      // Non-browser / unit-test fallback: flush synchronously on next microtask or via explicit flushNow()
      this.rafHandle = 1;
      queueMicrotask(() => {
        this.rafHandle = null;
        this.flush();
      });
    }
  }

  flush(): void {
    if (this.dirtySymbols.size === 0) return;
    const changed = Array.from(this.dirtySymbols);
    this.dirtySymbols.clear();
    this.version += 1;

    for (const symbol of changed) {
      const listeners = this.symbolListeners.get(symbol);
      if (listeners) {
        listeners.forEach((cb) => {
          try {
            cb();
          } catch (error) {
            console.error(`QuoteStore listener error for ${symbol}:`, error);
          }
        });
      }
    }
    this.globalListeners.forEach((cb) => {
      try {
        cb();
      } catch (error) {
        console.error("QuoteStore global listener error:", error);
      }
    });
  }

  private touchLru(symbol: string, quote: QuoteTick): void {
    if (this.quotes.has(symbol)) {
      this.quotes.delete(symbol);
    }
    this.quotes.set(symbol, quote);
    while (this.quotes.size > MAX_CACHED_SYMBOLS) {
      const oldest = this.quotes.keys().next().value;
      if (!oldest) break;
      // Preserve actively subscribed symbols when evicting LRU entries.
      if (this.symbolListeners.has(oldest)) {
        const activeQuote = this.quotes.get(oldest)!;
        this.quotes.delete(oldest);
        this.quotes.set(oldest, activeQuote);
        if (this.symbolListeners.size >= MAX_CACHED_SYMBOLS) break;
        continue;
      }
      this.quotes.delete(oldest);
    }
  }

  updateQuote(symbol: string, incoming: QuoteTick, options?: { immediate?: boolean }): boolean {
    const key = this.normalize(symbol);
    if (!key || !incoming) return false;
    const current = this.quotes.get(key);
    if (!isNewerQuote(incoming, current)) return false;
    this.touchLru(key, incoming);
    this.dirtySymbols.add(key);
    if (options?.immediate) {
      this.flush();
    } else {
      this.scheduleFlush();
    }
    return true;
  }

  updateQuotes(batch: Record<string, QuoteTick>, options?: { immediate?: boolean }): number {
    if (!batch) return 0;
    let updated = 0;
    for (const [symbol, quote] of Object.entries(batch)) {
      const key = this.normalize(symbol);
      if (!key || !quote) continue;
      if (isNewerQuote(quote, this.quotes.get(key))) {
        this.touchLru(key, quote);
        this.dirtySymbols.add(key);
        updated += 1;
      }
    }
    if (updated > 0) {
      if (options?.immediate) this.flush();
      else this.scheduleFlush();
    }
    return updated;
  }

  getQuote(symbol?: string | null): QuoteTick | undefined {
    const key = this.normalize(symbol);
    if (!key) return undefined;
    return this.quotes.get(key);
  }

  getAllQuotes(): Record<string, QuoteTick> {
    if (this.snapshotVersion !== this.version) {
      this.snapshotCache = Object.fromEntries(this.quotes.entries());
      this.snapshotVersion = this.version;
    }
    return this.snapshotCache;
  }

  subscribe(symbol: string | null | undefined, listener: Listener): () => void {
    const key = this.normalize(symbol);
    if (!key) return () => {};
    let set = this.symbolListeners.get(key);
    if (!set) {
      set = new Set();
      this.symbolListeners.set(key, set);
    }
    set.add(listener);
    return () => {
      const current = this.symbolListeners.get(key);
      if (!current) return;
      current.delete(listener);
      if (current.size === 0) {
        this.symbolListeners.delete(key);
      }
    };
  }

  subscribeAny(listener: Listener): () => void {
    this.globalListeners.add(listener);
    return () => {
      this.globalListeners.delete(listener);
    };
  }

  evict(symbol: string): void {
    const key = this.normalize(symbol);
    if (!key) return;
    if (!this.symbolListeners.has(key)) {
      this.quotes.delete(key);
      this.version += 1;
    }
  }

  clear(): void {
    this.quotes.clear();
    this.dirtySymbols.clear();
    this.version += 1;
    this.snapshotCache = {};
    this.snapshotVersion = this.version;
    this.globalListeners.forEach((cb) => cb());
  }

  get size(): number {
    return this.quotes.size;
  }
}

export const quoteStore = new QuoteStore();

/** Subscribe a component strictly to ticks for a single symbol. */
export function useQuote(symbol?: string | null): QuoteTick | undefined {
  return useSyncExternalStore(
    (onChange) => quoteStore.subscribe(symbol, onChange),
    () => quoteStore.getQuote(symbol),
  );
}

/**
 * Boolean selector that ONLY triggers re-renders on `false <-> true` transitions,
 * avoiding 5–60 Hz re-renders in OrderTicket once a live observation arrives.
 */
export function useHasObservedQuote(symbol?: string | null): boolean {
  return useSyncExternalStore(
    (onChange) => quoteStore.subscribe(symbol, onChange),
    () => isObservedQuote(quoteStore.getQuote(symbol)),
  );
}

/** Subscribe strictly to a specific subset of symbols (e.g. visible positions or watchlist). */
export function useQuotesForSymbols(symbols: string[]): Record<string, QuoteTick> {
  const stableKey = useMemo(
    () => [...new Set(symbols.filter(Boolean))].sort().join("|"),
    [symbols],
  );
  const symbolList = useMemo(() => (stableKey ? stableKey.split("|") : []), [stableKey]);
  const cacheRef = useRef<{ key: string; snapshot: Record<string, QuoteTick> }>({
    key: "",
    snapshot: {},
  });

  return useSyncExternalStore(
    (onChange) => {
      if (!symbolList.length) return () => {};
      const unsubs = symbolList.map((sym) => quoteStore.subscribe(sym, onChange));
      return () => unsubs.forEach((fn) => fn());
    },
    () => {
      let changed = cacheRef.current.key !== stableKey;
      const next: Record<string, QuoteTick> = {};
      for (const sym of symbolList) {
        const tick = quoteStore.getQuote(sym);
        if (tick) next[sym] = tick;
        if (cacheRef.current.snapshot[sym] !== tick) changed = true;
      }
      if (changed) {
        cacheRef.current = { key: stableKey, snapshot: next };
      }
      return cacheRef.current.snapshot;
    },
  );
}
