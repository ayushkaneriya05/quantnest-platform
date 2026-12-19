import { useEffect, useState } from "react";
import PropTypes from "prop-types";
import { Link } from "react-router-dom";
import { ArrowUpRight, ChevronDown } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/shared/components/ui/table";
import { executionReportsApi } from "@/shared/services/executionReportsApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import { formatCurrency, formatNumber } from "@/shared/utils/formatters";
import { pnlTone } from "@/features/journal/hooks/useReviewWorkspace";
import { modesBySource } from "../overviewModes";

export default function OverviewReview({ day, modes }) {
  const [open, setOpen] = useState(false);
  const [review, setReview] = useState(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const data = review?.data;
  const current = review != null && (!day || day === review.day || day === data.date_to);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setError("");
    executionReportsApi.overviewReview(controller.signal)
      .then(({ data }) => { if (!controller.signal.aborted) setReview({ day, data }); })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(getApiErrorMessage(reason, "Could not load the execution review."));
      });
    return () => controller.abort();
  }, [open, day, retry]);

  return <details className="group min-w-0 rounded-xl border bg-card" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="flex cursor-pointer list-none items-center justify-between gap-2 rounded-xl px-3 py-2.5 text-sm font-semibold hover:bg-muted/50 [&::-webkit-details-marker]:hidden">
      30-day execution review
      <ChevronDown size={16} className="shrink-0 text-muted-foreground transition-transform group-open:rotate-180" aria-hidden="true" />
    </summary>
    {open && <div className="border-t">
      {error ? <div className="flex items-center justify-between gap-2 px-3 py-2">
        <p role="alert" className="text-xs text-loss">{error}</p>
        <Button variant="outline" size="sm" onClick={() => setRetry((value) => value + 1)}>Retry</Button>
      </div> : current ? <Table aria-label="30-day execution review" className="text-xs [&_th]:whitespace-normal [&_th]:px-2 [&_td]:px-2 sm:[&_th]:px-3 sm:[&_td]:px-3">
        <TableHeader><TableRow className="hover:bg-transparent">
          <TableHead scope="col">Execution mode</TableHead>
          <TableHead scope="col" className="text-right">Realized</TableHead>
          <TableHead scope="col" className="text-right">Closes</TableHead>
          <TableHead scope="col" className="text-right">Win rate</TableHead>
        </TableRow></TableHeader>
        <TableBody>
          {modes.map(({ source }) => {
            const row = data.rows.find((item) => item.source === source);
            if (!row) return null;
            const mode = modesBySource[source];
            return <TableRow key={source} className="hover:bg-transparent">
              <th scope="row" className="py-2 text-left">
                <Link to={`/reports?source=${source}&date_from=${data.date_from}&date_to=${data.date_to}`} className="inline-flex items-center gap-1 hover:text-brand hover:underline">
                  {mode.shortLabel}<ArrowUpRight size={12} aria-hidden="true" />
                </Link>
                <div className="font-normal text-muted-foreground">{mode.basis}</div>
              </th>
              <TableCell className={`text-right font-medium tabular-nums ${pnlTone(row.realized_pnl)}`}>{formatCurrency(row.realized_pnl)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatNumber(row.closes, { maximumFractionDigits: 0 })}</TableCell>
              <TableCell className="text-right tabular-nums">{row.win_rate == null ? "—" : `${formatNumber(row.win_rate)}%`}</TableCell>
            </TableRow>;
          })}
        </TableBody>
      </Table> : <p role="status" className="px-3 py-2 text-xs text-muted-foreground">Loading review…</p>}
    </div>}
  </details>;
}

OverviewReview.propTypes = { day: PropTypes.string, modes: PropTypes.array.isRequired };
