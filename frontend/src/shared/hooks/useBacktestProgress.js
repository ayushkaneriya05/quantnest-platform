import { useEffect, useRef } from "react";
import { wsManager } from "../realtime/wsManager";
import { BacktestProgressEventSchema } from "../schemas/api";

export function useBacktestProgress(
  backtestId,
  onProgress,
  onComplete,
  onError,
  onReconnect,
  { enabled = true, monteCarlo = false } = {},
) {
  const callbacks = useRef({});
  callbacks.current = { onProgress, onComplete, onError, onReconnect };

  useEffect(() => {
    if (!enabled) return undefined;
    return wsManager.acquire("/ws/backtest/progress/", {
      onOpen: (reconnected) => {
        if (reconnected) callbacks.current.onReconnect?.();
      },
      onMessage: (raw) => {
        const parsed = BacktestProgressEventSchema.safeParse(raw);
        if (!parsed.success) return;
        const data = parsed.data;
        const eventId = monteCarlo ? data.monte_carlo_run_id : data.run_id;
        if (eventId == null || (backtestId && String(eventId) !== String(backtestId))) {
          return;
        }
        if (["COMPLETED", "CANCELLED"].includes(data.status)) {
          callbacks.current.onComplete?.(data);
        } else if (data.status === "FAILED") {
          callbacks.current.onError?.(data);
        } else {
          callbacks.current.onProgress?.(data);
        }
      },
    });
  }, [backtestId, enabled, monteCarlo]);
}
