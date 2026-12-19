const fees = [
  ['brokerage', 'brokerage', 'Brokerage'],
  ['stt', 'stt', 'STT / CTT'],
  ['exchange_charges', 'exchange_txn', 'Exchange transaction charges'],
  ['clearing_charges', 'clearing', 'Clearing charges'],
  ['ipft', 'ipft', 'IPFT'],
  ['sebi_fee', 'sebi', 'SEBI turnover fee'],
  ['stamp_duty', 'stamp_duty', 'Stamp duty'],
  ['gst', 'gst', 'GST'],
];

const cents = (amount) => {
  const value = Number(amount ?? 0);
  return Number.isFinite(value) ? Math.round(value * 100) : 0;
};
const sum = (values) => values.reduce((total, value) => total + value, 0);

export function chargeDetails(total, breakdown, summary, settlementFee) {
  const entry = breakdown?.entry_charges;
  const exit = breakdown?.exit_charges;
  const settlement = breakdown?.settlement_charges ?? settlementFee;
  const split = Boolean(entry || exit);
  const rows = fees.map(([key, summaryKey, label]) => ({
    label,
    entry: cents(entry?.[key]),
    exit: cents(exit?.[key]),
    total: summary ? cents(summary[summaryKey]) : split
      ? cents(entry?.[key]) + cents(exit?.[key])
      : cents(breakdown?.[key]),
  }));
  rows.push({
    label: 'Settlement fees',
    entry: 0,
    exit: 0,
    total: cents(summary?.settlement ?? settlement?.total ?? settlement?.settlement_fee ?? settlement),
  });
  const recordedTotal = cents(total);
  const itemized = rows.filter((row) => row.total !== 0);
  const remainder = recordedTotal - sum(itemized.map((row) => row.total));
  return {
    split,
    rows: itemized,
    remainder,
    total: recordedTotal,
    entryTotal: cents(entry?.total),
    exitTotal: cents(exit?.total),
  };
}
