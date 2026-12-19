import { useEffect, useState } from "react";
import PropTypes from "prop-types";
import { Badge } from "@/shared/components/ui/badge";
import { TooltipHint } from "@/shared/components/ui/tooltip";
import api from "@/shared/services/api";

export default function LiveSyncStatus({ isConnected }) {
  const [backendStatus, setBackendStatus] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    const poll = async () => {
      try {
        const { data } = await api.get("/trading/status/", { signal: controller.signal, timeout: 8000 });
        if (!controller.signal.aborted) setBackendStatus(data ?? null);
      } catch {
        if (!controller.signal.aborted) setBackendStatus(null);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 15000);
      }
    };
    poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);

  const engineDown = backendStatus && backendStatus.execution_running === false;
  const feedDown = backendStatus && backendStatus.market_data === false;

  let label = "Live";
  let tone = "border-success/70 bg-success/5 text-success";
  let dot = "bg-success";
  let hint = "WebSocket connected · execution engine & market data healthy";

  if (engineDown) {
    label = "Engine offline";
    tone = "border-loss/70 bg-loss/10 text-loss";
    dot = "animate-pulse bg-loss";
    hint = "Execution workers are currently offline. Automated orders will not fire until workers recover.";
  } else if (feedDown) {
    label = "Feed offline";
    tone = "border-warning/70 bg-warning/10 text-warning";
    dot = "animate-pulse bg-warning";
    hint = "The market-data provider is disconnected. Quotes may be stale.";
  } else if (!isConnected || !backendStatus) {
    label = "Syncing";
    tone = "border-warning/70 bg-warning/5 text-warning";
    dot = "animate-pulse bg-warning";
    hint = backendStatus ? "Live updates reconnecting." : "Waiting for execution and market-data status.";
  }

  return (
    <TooltipHint content={hint}>
      <span className="inline-flex" tabIndex={0}>
        <Badge
          variant="outline"
          role="status"
          aria-label={hint}
          className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${tone}`}
        >
          <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
          {label}
        </Badge>
      </span>
    </TooltipHint>
  );
}

LiveSyncStatus.propTypes = { isConnected: PropTypes.bool };
