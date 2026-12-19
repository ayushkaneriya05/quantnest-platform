import { useEffect, useState } from "react";
import PropTypes from "prop-types";
import { ChevronDown, X } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/components/ui/popover";
import { chargeDetails } from "@/shared/utils/chargeDetails";
import { formatCurrency } from "@/shared/utils/formatters";

const money = (cents) => formatCurrency(cents / 100);

export default function ChargeDetails({ total, breakdown, settlementFee, description, loadSummary }) {
  const [open, setOpen] = useState(false);
  const [summary, setSummary] = useState(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!open || !loadSummary) return;
    const controller = new AbortController();
    loadSummary(controller.signal)
      .then(({ data }) => { if (!controller.signal.aborted) setSummary(data); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [open, loadSummary]);

  const changeOpen = (value) => {
    setOpen(value);
    if (!value) {
      setSummary(null);
      setError(false);
    }
  };

  const triggerAmount = formatCurrency(total);
  if (total == null) return <span>—</span>;
  const details = open && chargeDetails(summary?.total ?? total, breakdown, summary?.breakdown, settlementFee);

  return <Popover open={open} onOpenChange={changeOpen}>
    <PopoverTrigger asChild>
      <Button type="button" variant="ghost" size="content"
        className="min-h-6 gap-0.5 px-0.5 text-[length:inherit] tabular-nums [&_svg]:size-3"
        aria-label={`View charge breakdown, ${triggerAmount}`}>
        {triggerAmount}<ChevronDown className="size-3 text-muted-foreground" aria-hidden />
      </Button>
    </PopoverTrigger>
    <PopoverContent align="end" className="w-max min-w-56 p-3 text-left text-xs" aria-label="Charge breakdown">
      {details && <>
        <div className="flex items-center justify-between gap-3">
          <h3 className="font-semibold">Charge breakdown</h3>
          <Button type="button" variant="ghost" size="content" className="size-6"
            aria-label="Close charge breakdown" onClick={() => changeOpen(false)}>
            <X aria-hidden />
          </Button>
        </div>
        {description && <p className="mt-1 text-muted-foreground">{description}</p>}
        {loadSummary && !summary && !error ? <p role="status" className="mt-2 text-muted-foreground">Loading charges…</p>
          : error ? <p role="alert" className="mt-2 text-muted-foreground">Could not load the breakdown. Close and reopen to retry.</p>
          : details.rows.length === 0 && <p className="mt-2 text-muted-foreground">
            {details.total === 0 ? "No charges recorded." : "Itemized charges are unavailable for this record."}
          </p>}
        <table className="mt-2 w-full tabular-nums [&_td]:py-0.5 [&_th]:py-0.5">
          {details.split && <thead><tr className="border-b text-muted-foreground">
            <th scope="col" className="text-left font-normal">Fee</th>
            <th scope="col" className="pl-3 text-right font-normal">Entry</th>
            <th scope="col" className="pl-3 text-right font-normal">Exit</th>
            <th scope="col" className="pl-3 text-right font-normal">Total</th>
          </tr></thead>}
          <tbody>
            {details.rows.map((row) => <tr key={row.label}>
              <th scope="row" className="text-left font-normal">{row.label}</th>
              {details.split && <>
                <td className="whitespace-nowrap pl-3 text-right">{money(row.entry)}</td>
                <td className="whitespace-nowrap pl-3 text-right">{money(row.exit)}</td>
              </>}
              <td className="whitespace-nowrap pl-3 text-right">{money(row.total)}</td>
            </tr>)}
            {details.rows.length > 0 && details.remainder !== 0 && <tr>
              <th scope="row" className="text-left font-normal">{details.remainder > 0 ? "Unitemized charges" : "Difference from recorded total"}</th>
              {details.split && <td colSpan={2} />}
              <td className="whitespace-nowrap pl-3 text-right">{money(details.remainder)}</td>
            </tr>}
          </tbody>
          <tfoot><tr className="border-t font-semibold">
            <th scope="row" className="text-left">Recorded total</th>
            {details.split && <>
              <td className="whitespace-nowrap pl-3 text-right">{money(details.entryTotal)}</td>
              <td className="whitespace-nowrap pl-3 text-right">{money(details.exitTotal)}</td>
            </>}
            <td className="whitespace-nowrap pl-3 text-right">{money(details.total)}</td>
          </tr></tfoot>
        </table>
      </>}
    </PopoverContent>
  </Popover>;
}

ChargeDetails.propTypes = {
  total: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
  breakdown: PropTypes.object,
  settlementFee: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
  description: PropTypes.string,
  loadSummary: PropTypes.func,
};
