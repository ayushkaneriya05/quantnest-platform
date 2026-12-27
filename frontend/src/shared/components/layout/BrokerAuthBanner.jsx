import { BrokerLabel } from "@/shared/components/BrokerLogo";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AlertTriangle, RefreshCw, X } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { brokersApi, startBrokerConnection } from "@/shared/services/brokersApi";
import { usePlatform } from "@/shared/context/platform";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";

export default function BrokerAuthBanner() {
  const { executionScopes, loading: platformLoading } = usePlatform();
  const { notify } = useNotifications();
  const navigate = useNavigate();
  const [expiredBrokers, setExpiredBrokers] = useState([]);
  const [dismissed, setDismissed] = useState(false);
  const [reconnectingId, setReconnectingId] = useState(null);

  const liveEnabled = executionScopes.includes("live");

  useEffect(() => {
    if (platformLoading || !liveEnabled) return;
    let active = true;
    const refresh = () => brokersApi
      .getCredentials({ page_size: 20 })
      .then(({ data }) => {
        if (!active) return;
        const rows = data?.results || data || [];
        const now = Date.now();
        const expired = rows.filter((cred) => {
          if (!cred.is_active) return false;
          if (!cred.session_expires_at) return Boolean(cred.is_verified);
          return new Date(cred.session_expires_at).getTime() <= now;
        });
        setExpiredBrokers(expired);
      })
      .catch(() => {});
    refresh();
    window.addEventListener("broker-connection-changed", refresh);
    return () => {
      active = false;
      window.removeEventListener("broker-connection-changed", refresh);
    };
  }, [platformLoading, liveEnabled]);

  if (!liveEnabled || dismissed || expiredBrokers.length === 0) return null;

  const primary = expiredBrokers[0];
  const handleReconnect = async () => {
    try {
      setReconnectingId(primary.id);
      await startBrokerConnection(primary.id, navigate);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to initiate broker reconnect"));
    } finally {
      setReconnectingId(null);
    }
  };

  return (
    <div
      role="alert"
      className="flex flex-wrap items-center justify-between gap-2 border-b border-warning/40 bg-warning/10 px-4 py-2 text-xs text-foreground"
    >
      <div className="flex items-center gap-2">
        <AlertTriangle className="h-4 w-4 shrink-0 text-warning" />
        <span>
          <strong><BrokerLabel broker={primary.broker_name} account={primary.label} /></strong>
          {expiredBrokers.length > 1 ? ` (+${expiredBrokers.length - 1} more)` : ""} session expired — reconnect to resume live orders.
        </span>
      </div>
      <div className="flex items-center gap-2">
        <Button size="sm" variant="warning" className="h-7 px-2.5 text-xs" disabled={reconnectingId === primary.id} onClick={handleReconnect}>
          <RefreshCw className={`mr-1 h-3 w-3 ${reconnectingId === primary.id ? "animate-spin" : ""}`} />
          Reconnect now
        </Button>
        <Link to="/brokers" className="text-xs font-medium text-brand hover:underline">
          Brokers
        </Link>
        <Button
          size="icon"
          variant="ghost"
          className="h-6 w-6"
          onClick={() => setDismissed(true)}
          aria-label="Dismiss broker session banner"
        >
          <X className="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  );
}
