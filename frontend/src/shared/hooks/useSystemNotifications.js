import { useEffect, useRef, useState, useCallback } from "react";
import { useDispatch, useSelector } from "react-redux";
import { useNotify } from "./useNotifications";
import { notificationApi } from "../services/notificationApi";
import { readAccessToken } from "../services/authSession";
import { logout } from "../store/authSlice";
import { store } from "../store/index";
import { wsManager } from "../realtime/wsManager";
import { NotificationEventSchema } from "../schemas/api";

export function useSystemNotifications() {
  const { notify } = useNotify();
  const dispatch = useDispatch();
  // Connect based on auth state boolean + userId, NOT accessToken string, so 15-min JWT refresh never drops the socket
  // while cross-tab user switches cleanly rebind the user channel.
  const isAuthenticated = useSelector((state) => Boolean(state.auth.isAuthenticated && state.auth.accessToken));
  const userId = useSelector((state) => state.auth.user?.id);
  const [unreadCount, setUnreadCount] = useState(0);
  const [connected, setConnected] = useState(false);
  const seenNotificationIdsRef = useRef(new Set());

  useEffect(() => {
    seenNotificationIdsRef.current.clear();
    setUnreadCount(0);
  }, [userId]);

  useEffect(() => {
    if (!isAuthenticated || !userId) {
      setConnected(false);
      return undefined;
    }
    let mounted = true;
    const release = wsManager.acquire("/ws/notifications/", {
      onStatusChange: (_status, isConnected) => {
        if (mounted) setConnected(isConnected);
      },
      onOpen: () => {
        notificationApi
          .getSummary()
          .then(({ data }) => {
            if (mounted) setUnreadCount(Math.max(0, Number(data?.unread) || 0));
          })
          .catch((error) => {
            console.error("Failed to refresh unread notification count", error);
          });
      },
      onMessage: (raw) => {
        const parsed = NotificationEventSchema.safeParse(raw);
        if (!parsed.success) return;
        const payload = parsed.data;
        if (payload.type === "auth.revoked") {
          const currentToken = store.getState().auth.accessToken;
          if (payload.session_id === readAccessToken(currentToken)?.session_id) {
            dispatch(logout());
          }
          return;
        }
        if (payload.type === "notification" && payload.data) {
          const { id, title, message, type } = payload.data;
          if (id != null) {
            const key = String(id);
            if (seenNotificationIdsRef.current.has(key)) return;
            seenNotificationIdsRef.current.add(key);
            if (seenNotificationIdsRef.current.size > 500) {
              const oldestId = seenNotificationIdsRef.current.values().next().value;
              seenNotificationIdsRef.current.delete(oldestId);
            }
          }
          setUnreadCount((prev) => prev + 1);
          const notifyByType = {
            INFO: notify.info,
            WARNING: notify.warning,
            CRITICAL: notify.critical,
          };
          (notifyByType[type] || notify.info)(message, {
            title,
            duration: type === "CRITICAL" ? 8000 : 5000,
          });
        }
      },
    });
    return () => {
      mounted = false;
      release();
    };
  }, [isAuthenticated, userId, dispatch, notify]);

  const syncUnreadCount = useCallback((count) => {
    setUnreadCount(Math.max(0, Number(count) || 0));
  }, []);

  return {
    connected,
    unreadCount,
    syncUnreadCount,
  };
}
