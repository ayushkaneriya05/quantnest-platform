import AppRoutes from "./AppRoutes";
import { useEffect } from "react";
import { useAuthSession } from "@/shared/hooks/useAuthSession";
import { useViewportHeight } from "@/shared/hooks/useViewportHeight";
import ErrorBoundary from "@/shared/components/ErrorBoundary";
import { EnumsProvider } from "@/shared/context/EnumsContext";
import PlatformProvider from '@/shared/context/PlatformProvider';

import { NotificationContainer } from "@/shared/components/ui/notification";

import { useNotify, useToastList } from "@/shared/hooks/useNotifications";
import { reportClientError } from "@/shared/services/clientErrors";

function ToastOverlay() {
  const { notifications, removeNotification } = useToastList();
  return <NotificationContainer notifications={notifications} onClose={removeNotification} />;
}

function AppContent() {
  useViewportHeight();
  useAuthSession();
  const { notify } = useNotify();

  // Global error handler for unhandled promise rejections
  useEffect(() => {
    const handleUnhandledRejection = (event) => {
      if ((import.meta.env || {}).DEV) console.error("Unhandled promise rejection:", event.reason);
      reportClientError("app_failure", {
        message: event.reason?.message || String(event.reason || ""),
        stack: event.reason?.stack,
      });
      notify.error("An unexpected error occurred");
    };

    window.addEventListener("unhandledrejection", handleUnhandledRejection);

    return () => {
      window.removeEventListener(
        "unhandledrejection",
        handleUnhandledRejection,
      );
    };
  }, [notify]);

  return (
    <div className="min-h-[var(--viewport-height)] bg-background text-foreground">
      <AppRoutes />

      {/* Global Notification System — isolated so toasts never re-render AppContent */}
      <ToastOverlay />
    </div>
  );
}

import { SystemNotificationsProvider } from "@/shared/context/SystemNotificationsContext";

function App() {
  return (
    <ErrorBoundary>
      <PlatformProvider>
      <SystemNotificationsProvider>
        <EnumsProvider>
          <AppContent />
        </EnumsProvider>
      </SystemNotificationsProvider>
      </PlatformProvider>
    </ErrorBoundary>
  );
}

export default App;
