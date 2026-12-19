import { useCallback, useEffect, useRef, useState } from "react";
import { useLiveTradingWebSocket } from "@/shared/hooks/useLiveTradingWebSocket";
import { subscribePaperUpdates, usePaperTradingWebSocket } from "@/shared/hooks/usePaperTradingWebSocket";
import { subscribeTerminalUpdates } from "@/shared/hooks/useWebSocket";
import { executionReportsApi } from "@/shared/services/executionReportsApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";

const ledgerEvents = new Set(["POSITION_UPDATE", "ACCOUNT_UPDATE", "TRADE_UPDATE", "SESSION_UPDATE", "RECONNECTED"]);
const ledgerRefreshDelay = 1500;
const statusRefreshInterval = 60_000;

export function useOverviewSnapshot({ enabled, paperEnabled, liveEnabled }) {
  const [snapshot, setSnapshot] = useState({ data: null, error: "", refreshing: true });
  const request = useRef(null);
  const schedule = useRef(null);
  const refresh = useCallback(() => request.current?.(), []);
  const onLedgerUpdate = useCallback((event) => {
    if (ledgerEvents.has(event?.event_type)) schedule.current?.();
  }, []);

  usePaperTradingWebSocket({ enabled: enabled && paperEnabled });
  useLiveTradingWebSocket(onLedgerUpdate, { enabled: enabled && liveEnabled });

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    let inFlight = false;
    let pendingLedgerChange = false;
    let timer = null;

    const scheduleRefresh = () => {
      if (controller.signal.aborted || document.hidden) return;
      pendingLedgerChange = true;
      if (!inFlight && timer === null) timer = window.setTimeout(load, ledgerRefreshDelay);
    };

    async function load() {
      if (inFlight || controller.signal.aborted || document.hidden) return;
      window.clearTimeout(timer);
      timer = null;
      inFlight = true;
      pendingLedgerChange = false;
      setSnapshot((previous) => ({ ...previous, refreshing: true }));
      try {
        const { data } = await executionReportsApi.overview(controller.signal);
        if (!controller.signal.aborted) setSnapshot({ data, error: "", refreshing: false });
      } catch (error) {
        if (!controller.signal.aborted) setSnapshot((previous) => ({
          ...previous,
          error: getApiErrorMessage(error, "Could not refresh Overview."),
          refreshing: false,
        }));
      } finally {
        inFlight = false;
        if (pendingLedgerChange) scheduleRefresh();
      }
    }

    request.current = load;
    schedule.current = scheduleRefresh;
    const unsubscribeTerminal = subscribeTerminalUpdates(onLedgerUpdate);
    const unsubscribePaper = paperEnabled ? subscribePaperUpdates(onLedgerUpdate) : undefined;
    const periodic = window.setInterval(load, statusRefreshInterval);
    const onVisibility = () => {
      if (document.hidden) {
        window.clearTimeout(timer);
        timer = null;
      } else {
        load();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.clearInterval(periodic);
      unsubscribeTerminal();
      unsubscribePaper?.();
      document.removeEventListener("visibilitychange", onVisibility);
      request.current = null;
      schedule.current = null;
    };
  }, [enabled, paperEnabled, liveEnabled, onLedgerUpdate]);

  return { ...snapshot, refresh };
}
