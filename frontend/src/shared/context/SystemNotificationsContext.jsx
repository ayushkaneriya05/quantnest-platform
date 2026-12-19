import { createContext, useContext, useMemo } from "react";
import PropTypes from "prop-types";
import { useSystemNotifications } from "../hooks/useSystemNotifications";

const SystemNotificationsContext = createContext(null);

export function SystemNotificationsProvider({ children }) {
  const { connected, unreadCount, syncUnreadCount } = useSystemNotifications();

  const value = useMemo(
    () => ({ connected, unreadCount, syncUnreadCount }),
    [connected, unreadCount, syncUnreadCount],
  );

  return (
    <SystemNotificationsContext.Provider value={value}>
      {children}
    </SystemNotificationsContext.Provider>
  );
}

SystemNotificationsProvider.propTypes = {
  children: PropTypes.node.isRequired,
};

export function useSystemNotificationsContext() {
  const context = useContext(SystemNotificationsContext);
  if (!context) {
    throw new Error("useSystemNotificationsContext must be used within a SystemNotificationsProvider");
  }
  return context;
}
