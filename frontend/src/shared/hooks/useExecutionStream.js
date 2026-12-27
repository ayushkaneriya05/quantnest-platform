import { useEffect, useRef, useState } from "react";
import { wsManager } from "../realtime/wsManager";
import { ExecutionEventSchema } from "../schemas/api";
import { useStableCallback } from "./useStableCallback";

export function useExecutionStream(mode, onMessage, enabled = true) {
  const [isConnected, setConnected] = useState(false);
  const deliver = useStableCallback(onMessage);

  useEffect(() => {
    if (!enabled) {
      setConnected(false);
      return undefined;
    }
    return wsManager.acquire(`/ws/${mode}/`, {
      onStatusChange: (_, connected) => setConnected(connected),
      onOpen: (reconnected) => {
        if (reconnected) deliver({ event_type: "RECONNECTED" });
      },
      onMessage: (raw) => {
        const parsed = ExecutionEventSchema.safeParse(raw);
        if (parsed.success) deliver(parsed.data);
      },
    });
  }, [mode, enabled, deliver]);

  return { isConnected: enabled && isConnected };
}

// One fill can publish several order, position and account events. Refresh
// the page once per burst, without postponing updates on a continuous stream.
export function usePaperRefresh(onRefresh) {
  const refresh = useStableCallback(onRefresh);
  const timer = useRef(null);
  useEffect(() => () => {
    clearTimeout(timer.current);
    timer.current = null;
  }, []);
  return useExecutionStream("paper", () => {
    if (timer.current !== null) return;
    timer.current = setTimeout(() => {
      timer.current = null;
      refresh();
    }, 150);
  });
}
