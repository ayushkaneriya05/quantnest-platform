import PropTypes from "prop-types";
import { Link } from "react-router-dom";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/shared/components/ui/table";
import { formatCurrency, formatDate, formatNumber } from "@/shared/utils/formatters";
import { pnlTone } from "@/features/journal/hooks/useReviewWorkspace";

export default function ExecutionPnlSummary({ rows, loading, day }) {
  return (
    <section aria-labelledby="overview-pnl-heading" aria-busy={loading} className="min-w-0 overflow-hidden rounded-xl border bg-card">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b px-3 py-2.5">
        <h2 id="overview-pnl-heading" className="text-sm font-semibold">Trading today</h2>
        <span className="text-xs text-muted-foreground">{day ? `${formatDate(day, { day: "numeric", month: "short" })} · IST` : "IST"}</span>
      </div>
      <Table aria-labelledby="overview-pnl-heading" className="text-xs [&_th]:whitespace-normal [&_td]:px-2 [&_th]:px-2 sm:[&_td]:px-3 sm:[&_th]:px-3">
        <TableHeader>
          <TableRow className="bg-muted/25 hover:bg-muted/25">
            <TableHead scope="col">Execution mode</TableHead>
            <TableHead scope="col" className="text-right">Realized today</TableHead>
            <TableHead scope="col" className="text-right">Unrealized P&amp;L</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(({ key, label, basis, href, realized, positions }) => {
            const count = positions.count;
            const unpriced = positions.unpriced_positions ?? 0;
            const unrealized = !loading && (count === 0 || unpriced < count) ? positions.unrealized_pnl : null;
            const closedPnl = loading ? null : realized;
            return (
              <TableRow key={key} className="hover:bg-transparent">
                <th scope="row" className="py-2 text-left font-normal">
                  <Link to={href} className="font-semibold hover:text-brand hover:underline focus-visible:underline">{label}</Link>
                  <div className="mt-0.5 text-muted-foreground">{basis}</div>
                </th>
                <TableCell className={`text-right font-semibold tabular-nums ${pnlTone(closedPnl)}`}>
                  {closedPnl == null ? "—" : formatCurrency(closedPnl)}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  <div className={`font-semibold ${pnlTone(unrealized)}`}>{unrealized == null ? "—" : formatCurrency(unrealized)}</div>
                  {!loading && count != null && (
                    <div className="mt-0.5 text-muted-foreground">
                      {formatNumber(count, { maximumFractionDigits: 0 })} open
                      {unpriced > 0 && <span className="text-warning"> · {formatNumber(unpriced, { maximumFractionDigits: 0 })} unpriced</span>}
                    </div>
                  )}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </section>
  );
}

ExecutionPnlSummary.propTypes = {
  rows: PropTypes.arrayOf(PropTypes.shape({
    key: PropTypes.string.isRequired,
    label: PropTypes.string.isRequired,
    basis: PropTypes.string.isRequired,
    href: PropTypes.string.isRequired,
    realized: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
    positions: PropTypes.object.isRequired,
  })).isRequired,
  loading: PropTypes.bool.isRequired,
  day: PropTypes.string,
};
