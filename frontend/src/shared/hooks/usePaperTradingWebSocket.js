import { useEffect } from "react";
import { useDispatch, useSelector } from "react-redux";
import { setPaperLastMessage } from "../store/websocketSlice";
import { wsManager } from "../realtime/wsManager";
import { ExecutionEventSchema } from "../schemas/api";

const paperListeners = new Set();

/** FIFO event subscription guaranteeing no rapid sequential Paper updates are dropped. */
export function subscribePaperUpdates(callback) {
  paperListeners.add(callback);
  return () => paperListeners.delete(callback);
}

export function usePaperTradingUpdate() {
  return useSelector((state) => state.websocket.paperLastMessage);
}

export function usePaperTradingWebSocket({ enabled = true } = {}) {
  const dispatch = useDispatch();

  useEffect(() => {
    if (!enabled) return undefined;
    return wsManager.acquire("/ws/paper/", {
      onOpen: (reconnected) => {
        if (reconnected) {
          const event = { event_type: "RECONNECTED" };
          paperListeners.forEach((cb) => cb(event));
          dispatch(setPaperLastMessage(event));
        }
      },
      onMessage: (raw) => {
        const parsed = ExecutionEventSchema.safeParse(raw);
        if (!parsed.success) return;
        const message = parsed.data;
        if (
          ["SESSION_UPDATE", "ORDER_UPDATE", "POSITION_UPDATE", "ACCOUNT_UPDATE"].includes(
            message.event_type,
          )
        ) {
          paperListeners.forEach((cb) => {
            try {
              cb(message);
            } catch (error) {
              console.error("Paper update listener error:", error);
            }
          });
          dispatch(setPaperLastMessage(message));
        }
      },
    });
  }, [dispatch, enabled]);
}
