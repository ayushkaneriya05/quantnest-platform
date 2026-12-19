import { useEffect, useRef, useState } from "react";
import { wsManager } from "../realtime/wsManager";
import { ExecutionEventSchema } from "../schemas/api";

export function useLiveTradingWebSocket(onMessageCallback, { enabled = true } = {}) {
  const [isConnected, setIsConnected] = useState(false);
  const callbackRef = useRef(onMessageCallback);
  callbackRef.current = onMessageCallback;

  useEffect(() => {
    if (!enabled) {
      setIsConnected(false);
      return undefined;
    }
    return wsManager.acquire("/ws/live/", {
      onStatusChange: (_status, connected) => setIsConnected(connected),
      onOpen: (reconnected) => {
        if (reconnected) callbackRef.current?.({ event_type: "RECONNECTED" });
      },
      onMessage: (raw) => {
        const parsed = ExecutionEventSchema.safeParse(raw);
        if (parsed.success) {
          callbackRef.current?.(parsed.data);
        }
      },
    });
  }, [enabled]);

  return { isConnected };
}
