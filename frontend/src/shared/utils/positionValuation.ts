import type { QuoteTick } from "@/shared/schemas/api";
import { isObservedQuote } from "./marketData";

export interface PositionLike {
  id: number | string;
  instrument_symbol: string;
  avg_price: number | string;
  current_price?: number | string | null;
  quantity: number | string;
  qty_multiplier?: number | string | null;
  side: string;
  settled_pnl?: number | string | null;
  mark_at?: string | null;
  is_priced?: boolean;
  account_id?: number | string;
  allocation_id?: number | string;
}

export interface PositionLiveMetrics {
  pnl: number;
  pnlPercent: number;
  livePrice: number;
  isLive: boolean;
}

export interface AccountValuationGroup {
  count: number;
  invested: number;
  current_value: number;
  unrealized_pnl: number;
  profitable: number;
  losing: number;
}

export interface ValuationSummary extends AccountValuationGroup {
  unpriced_positions: number;
  oldest_quote_at: string | null;
  by_account: Record<string, AccountValuationGroup>;
}

/** Value open exposure from one quote snapshot; never mix pages or persisted P&L. */
export function valuePositions(
  positions: PositionLike[],
  quotes: Record<string, QuoteTick | undefined>,
  sell: string,
  connected: boolean,
): { livePnLByPositionId: Record<string, PositionLiveMetrics>; summary: ValuationSummary } {
  const livePnLByPositionId: Record<string, PositionLiveMetrics> = {};
  const summary: ValuationSummary = {
    count: 0,
    invested: 0,
    current_value: 0,
    unrealized_pnl: 0,
    profitable: 0,
    losing: 0,
    unpriced_positions: 0,
    oldest_quote_at: null,
    by_account: {},
  };

  for (const position of positions) {
    const quote = quotes[position.instrument_symbol];
    const quoteTime = quote?.timestamp ? Date.parse(quote.timestamp) : Number.NaN;
    const markTime = position.mark_at ? Date.parse(position.mark_at) : Number.NaN;
    const hasQuote =
      isObservedQuote(quote) &&
      Number.isFinite(Number(quote?.price)) &&
      Number.isFinite(quoteTime) &&
      (!Number.isFinite(markTime) || quoteTime >= markTime);
    const average = Number(position.avg_price);
    const price = hasQuote
      ? Number(quote!.price)
      : Number(position.current_price) > 0
        ? Number(position.current_price)
        : average;
    const units = Number(position.quantity) * Number(position.qty_multiplier ?? 1);
    // Futures daily MTM is already in realized cash, so subtract it exactly once.
    const pnl =
      (price - average) * units * (position.side === sell ? -1 : 1) -
      Number(position.settled_pnl ?? 0);
    const invested = average * units;
    const priced = hasQuote || position.is_priced !== false;
    const at = hasQuote ? (quote?.timestamp ?? null) : (position.mark_at ?? null);
    livePnLByPositionId[String(position.id)] = {
      pnl,
      pnlPercent: invested > 0 ? (pnl / invested) * 100 : 0,
      livePrice: price,
      isLive: connected && hasQuote,
    };

    const amounts: AccountValuationGroup = {
      count: 1,
      invested,
      current_value: price * units,
      unrealized_pnl: pnl,
      profitable: Number(pnl > 0),
      losing: Number(pnl < 0),
    };
    const accountKey = String(position.account_id ?? position.allocation_id ?? "default");
    const group =
      summary.by_account[accountKey] ??
      (summary.by_account[accountKey] = {
        count: 0,
        invested: 0,
        current_value: 0,
        unrealized_pnl: 0,
        profitable: 0,
        losing: 0,
      });
    (Object.keys(amounts) as Array<keyof AccountValuationGroup>).forEach((key) => {
      summary[key] += amounts[key];
      group[key] += amounts[key];
    });
    if (!priced) summary.unpriced_positions += 1;
    if (
      priced &&
      at &&
      Number.isFinite(Date.parse(at)) &&
      (!summary.oldest_quote_at || Date.parse(at) < Date.parse(summary.oldest_quote_at))
    ) {
      summary.oldest_quote_at = at;
    }
  }
  return { livePnLByPositionId, summary };
}
