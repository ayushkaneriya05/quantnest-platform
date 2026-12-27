import { BrokerLabel } from "@/shared/components/BrokerLogo";
import { useCallback, useEffect, useState } from "react";
import PropTypes from "prop-types";
import { AlertTriangle, CheckCircle2, RefreshCw } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Badge } from "@/shared/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/shared/components/ui/table";
import { liveTradingApi } from "@/shared/services/liveTradingApi";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import { formatDateTime } from "@/shared/utils/formatters";

export default function PositionDriftBanner({ refreshKey = 0 }) {
  const { notify } = useNotifications();
  const [drift, setDrift] = useState({ has_drift: false, unacknowledged: false, records: [] });
  const [open, setOpen] = useState(false);
  const [checking, setChecking] = useState(false);
  const [ackingId, setAckingId] = useState(null);

  const loadDrift = useCallback(async (signal) => {
    try {
      const { data } = await liveTradingApi.getPositionDrift(signal);
      setDrift(data || { has_drift: false, unacknowledged: false, records: [] });
    } catch {
      // Ignore silent background drift fetch errors.
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadDrift(controller.signal);
    return () => controller.abort();
  }, [loadDrift, refreshKey]);

  const handleRecheck = async () => {
    try {
      setChecking(true);
      const { data } = await liveTradingApi.checkPositionDrift();
      setDrift(data || { has_drift: false, unacknowledged: false, records: [] });
      if (data?.has_drift) {
        notify.warning("Position drift still detected between QuantNest and broker.");
      } else {
        notify.success("Broker positions match QuantNest records.");
        setOpen(false);
      }
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to check broker position drift"));
    } finally {
      setChecking(false);
    }
  };

  const handleAcknowledge = async (credentialId) => {
    try {
      setAckingId(credentialId);
      await liveTradingApi.acknowledgeDrift(credentialId);
      await loadDrift();
      notify.info("Position drift acknowledged.");
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to acknowledge position drift"));
    } finally {
      setAckingId(null);
    }
  };

  const driftedRecords = (drift.records || []).filter((r) => r.has_drift && r.items?.length > 0);
  if (driftedRecords.length === 0) return null;

  const totalMismatches = driftedRecords.reduce((acc, rec) => acc + rec.items.length, 0);

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-loss/40 bg-loss/10 px-4 py-3 text-sm">
        <div className="flex items-start gap-2.5">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-loss" />
          <div>
            <p className="font-semibold text-foreground">
              Broker position drift detected ({totalMismatches} {totalMismatches === 1 ? "mismatch" : "mismatches"})
            </p>
            <p className="text-xs text-muted-foreground">
              QuantNest open live positions differ from your broker&apos;s net positions. Review before the next automated exit.
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" onClick={handleRecheck} disabled={checking}>
            <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${checking ? "animate-spin" : ""}`} />
            Re-check
          </Button>
          <Button size="sm" variant="destructive" onClick={() => setOpen(true)}>
            Inspect drift
          </Button>
        </div>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-loss" />
              QuantNest vs. Broker Position Drift
            </DialogTitle>
            <DialogDescription>
              Compare open net quantities tracked by QuantNest against live broker net positions. Out-of-band manual or RMS closures appear here.
            </DialogDescription>
          </DialogHeader>

          <div className="max-h-[60vh] space-y-4 overflow-y-auto pr-1">
            {driftedRecords.map((rec) => (
              <div key={rec.broker_credential_id} className="rounded-lg border border-border">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/40 px-3 py-2">
                  <div>
                    <span className="font-medium text-foreground">
                      <BrokerLabel broker={rec.broker_name} account={rec.broker_label} />
                    </span>
                    <span className="ml-2 text-xs text-muted-foreground">
                      Checked {formatDateTime(rec.checked_at)}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    {rec.acknowledged_at ? (
                      <Badge variant="outline" className="border-success/30 bg-success/10 text-success">
                        <CheckCircle2 className="mr-1 h-3 w-3" /> Acknowledged
                      </Badge>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={ackingId === rec.broker_credential_id}
                        onClick={() => handleAcknowledge(rec.broker_credential_id)}
                      >
                        Acknowledge
                      </Button>
                    )}
                  </div>
                </div>
                <Table>
                  <TableHeader>
                    <TableRow className="border-border hover:bg-transparent">
                      <TableHead>Symbol</TableHead>
                      <TableHead>Product</TableHead>
                      <TableHead className="text-right">QuantNest Qty</TableHead>
                      <TableHead className="text-right">Broker Qty</TableHead>
                      <TableHead className="text-right">Delta</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rec.items.map((item) => (
                      <TableRow key={`${item.symbol}:${item.product_type}`} className="border-border">
                        <TableCell className="font-medium">{item.symbol}</TableCell>
                        <TableCell className="text-xs text-muted-foreground">{item.product_type || "—"}</TableCell>
                        <TableCell className="text-right font-mono">{item.local_qty}</TableCell>
                        <TableCell className="text-right font-mono">{item.broker_qty}</TableCell>
                        <TableCell className="text-right font-mono font-semibold text-loss">
                          {item.delta > 0 ? `+${item.delta}` : item.delta}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            ))}
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={handleRecheck} disabled={checking}>
              <RefreshCw className={`mr-1.5 h-4 w-4 ${checking ? "animate-spin" : ""}`} />
              Re-check Broker Positions
            </Button>
            <Button onClick={() => setOpen(false)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

PositionDriftBanner.propTypes = {
  refreshKey: PropTypes.number,
};
