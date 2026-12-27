import { useCallback, useEffect } from "react";
import { useDispatch, useSelector } from "react-redux";
import {
  setConnected,
  setManualTradingTerminalUpdate,
} from "../store/websocketSlice";
import api from "../services/api";
import { useNotify } from "./useNotifications";
import { isObservedQuote, normalizeMarketSymbol as normalizeSymbol } from "../utils/marketData";
import { quoteStore } from "../realtime/quoteStore";
import { wsManager } from "../realtime/wsManager";
import { MarketDataFrameSchema } from "../schemas/api";

const MARKETDATA_PATH = "/ws/marketdata/";

const subscriptionCallbacks = new Map();
const subscriptionRefCounts = new Map();
const chartCallbacks = new Map();
const terminalCallbacks = new Set();
const fetchingPrices = new Map();

let activeConsumers = 0;
let releaseChannel = null;
let latestNotify = null;
let latestDispatch = null;

function notifySymbolSubscribers(symbol, payload) {
  if (!symbol || !subscriptionCallbacks.has(symbol)) return;
  subscriptionCallbacks.get(symbol).forEach((callback) => {
    try {
      callback(payload);
    } catch (error) {
      console.error(`Error in subscription callback for ${symbol}:`, error);
    }
  });
}

function sendMarketMessage(message) {
  return wsManager.send(MARKETDATA_PATH, message);
}

function handleMarketMessage(raw) {
  const parsed = MarketDataFrameSchema.safeParse(raw);
  if (!parsed.success) return;
  const data = parsed.data;

  if ("type" in data) {
    if (data.type === "subscription.error") {
      latestNotify?.warning(data.message, { title: "Market data unavailable" });
    } else if (data.type === "request.error") {
      latestNotify?.error(data.message, { title: "Market data request failed" });
    } else if (data.type === "tick" && data.data?.symbol) {
      const tick = data.data;
      if (quoteStore.updateQuote(tick.symbol, tick)) {
        notifySymbolSubscribers(tick.symbol, tick);
      }
    } else if (data.type === "chart.candle") {
      chartCallbacks
        .get(JSON.stringify([data.symbol, data.interval]))
        ?.forEach((callback) => callback(data.candle));
    }
    return;
  }

  if (["ORDER_UPDATE", "POSITION_UPDATE", "ACCOUNT_UPDATE"].includes(data.event_type)) {
    terminalCallbacks.forEach((callback) => {
      try {
        callback(data);
      } catch (error) {
        console.error("Terminal callback error:", error);
      }
    });
    latestDispatch?.(setManualTradingTerminalUpdate(data));
  }
}

function acquireMarketChannel() {
  if (releaseChannel) return;
  releaseChannel = wsManager.acquire(MARKETDATA_PATH, {
    onStatusChange: (_status, connected) => {
      latestDispatch?.(setConnected(connected));
    },
    onOpen: (reconnected) => {
      if (reconnected) {
        terminalCallbacks.forEach((callback) => callback({ event_type: "RECONNECTED" }));
      }
      subscriptionRefCounts.forEach((count, symbol) => {
        if (count > 0) {
          sendMarketMessage({ type: "subscribe", instrument: symbol });
        }
      });
      chartCallbacks.forEach((_callbacks, key) => {
        const [symbol, interval] = JSON.parse(key);
        sendMarketMessage({ type: "subscribe_chart", instrument: symbol, interval });
      });
    },
    onMessage: handleMarketMessage,
  });
}

function releaseMarketChannel() {
  if (releaseChannel) {
    const fn = releaseChannel;
    releaseChannel = null;
    fn();
  }
}

// Deliver every ledger event before React batches renders.
export function subscribeTerminalUpdates(callback) {
  terminalCallbacks.add(callback);
  return () => terminalCallbacks.delete(callback);
}

export function useWebSocket() {
  const { notify } = useNotify();
  const dispatch = useDispatch();
  const isConnected = useSelector((state) => state.websocket.isConnected);

  latestNotify = notify;
  latestDispatch = dispatch;

  useEffect(() => {
    activeConsumers += 1;
    acquireMarketChannel();
    return () => {
      activeConsumers = Math.max(0, activeConsumers - 1);
      if (activeConsumers === 0) {
        releaseMarketChannel();
      }
    };
  }, []);

  const connect = useCallback(() => {
    acquireMarketChannel();
  }, []);

  const disconnect = useCallback(() => {
    releaseMarketChannel();
  }, []);

  const sendMessage = useCallback((message) => sendMarketMessage(message), []);

  const subscribe = useCallback((symbol, callback) => {
    if (!symbol) return () => {};
    const normalizedSymbol = normalizeSymbol(symbol);

    if (callback) {
      if (!subscriptionCallbacks.has(normalizedSymbol)) {
        subscriptionCallbacks.set(normalizedSymbol, new Set());
      }
      subscriptionCallbacks.get(normalizedSymbol).add(callback);
    }

    const currentCount = subscriptionRefCounts.get(normalizedSymbol) || 0;
    subscriptionRefCounts.set(normalizedSymbol, currentCount + 1);

    if (currentCount === 0) {
      sendMarketMessage({
        type: "subscribe",
        instrument: normalizedSymbol,
      });
    }

    return () => {
      if (callback && subscriptionCallbacks.has(normalizedSymbol)) {
        const callbacks = subscriptionCallbacks.get(normalizedSymbol);
        callbacks.delete(callback);
        if (callbacks.size === 0) {
          subscriptionCallbacks.delete(normalizedSymbol);
        }
      }

      const nextCount = Math.max(0, (subscriptionRefCounts.get(normalizedSymbol) || 1) - 1);
      if (nextCount === 0) {
        subscriptionRefCounts.delete(normalizedSymbol);
        quoteStore.evict(normalizedSymbol);
        sendMarketMessage({
          type: "unsubscribe",
          instrument: normalizedSymbol,
        });
      } else {
        subscriptionRefCounts.set(normalizedSymbol, nextCount);
      }
    };
  }, []);

  const getLatestPrices = useCallback(async (symbols) => {
    const normalized = [...new Set(symbols.map(normalizeSymbol))];
    const missing = normalized.filter((symbol) => !fetchingPrices.has(symbol));
    for (let start = 0; start < missing.length; start += 1000) {
      const batch = missing.slice(start, start + 1000);
      const request = api
        .post("/market/quotes/", { symbols: batch })
        .then(({ data }) => {
          quoteStore.updateQuotes(data, { immediate: true });
          batch.forEach((symbol) => {
            const tick = quoteStore.getQuote(symbol);
            if (tick) notifySymbolSubscribers(symbol, tick);
          });
          return quoteStore.getAllQuotes();
        })
        .finally(() => {
          batch.forEach((symbol) => {
            if (fetchingPrices.get(symbol) === request) fetchingPrices.delete(symbol);
          });
        });
      // Prevent unhandledrejection if a batch fails while no consumer awaits every symbol.
      request.catch(() => {});
      batch.forEach((symbol) => fetchingPrices.set(symbol, request));
    }
    const pending = normalized.map((symbol) => [symbol, fetchingPrices.get(symbol)]);
    return Object.fromEntries(
      await Promise.all(
        pending.map(async ([symbol, promise]) => {
          const quotes = promise ? await promise : quoteStore.getAllQuotes();
          return [symbol, quotes?.[symbol] ?? null];
        }),
      ),
    );
  }, []);

  const getLatestPrice = useCallback(
    async (symbol, options = {}) => {
      if (!symbol) return null;
      const normalizedSymbol = normalizeSymbol(symbol);
      const liveTick = quoteStore.getQuote(normalizedSymbol);
      if (isObservedQuote(liveTick) && !options.force) {
        return liveTick;
      }
      try {
        return (await getLatestPrices([normalizedSymbol]))[normalizedSymbol];
      } catch {
        return null;
      }
    },
    [getLatestPrices],
  );

  const getTickData = useCallback(
    (symbol) => (symbol ? quoteStore.getQuote(normalizeSymbol(symbol)) ?? null : null),
    [],
  );

  const subscribeChart = useCallback((symbol, interval, callback) => {
    const normalizedSymbol = normalizeSymbol(symbol);
    const key = JSON.stringify([normalizedSymbol, interval]);
    if (!chartCallbacks.has(key)) {
      chartCallbacks.set(key, new Set());
      sendMarketMessage({ type: "subscribe_chart", instrument: normalizedSymbol, interval });
    }
    chartCallbacks.get(key).add(callback);
    return () => {
      const callbacks = chartCallbacks.get(key);
      callbacks?.delete(callback);
      if (!callbacks?.size) {
        chartCallbacks.delete(key);
        sendMarketMessage({ type: "unsubscribe_chart", instrument: normalizedSymbol, interval });
      }
    };
  }, []);

  return {
    isConnected,
    connect,
    disconnect,
    sendMessage,
    subscribe,
    subscribeChart,
    getLatestPrice,
    getLatestPrices,
    getTickData,
  };
}
