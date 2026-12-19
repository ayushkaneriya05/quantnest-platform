import ChargeDetails from '@/shared/components/ChargeDetails';
import { formatCurrency, formatDateTime, formatNumber } from '@/shared/utils/formatters';

export const settlementColumns = [
  ['Event', (row) => row.kind],
  ['Quantity', (row) => formatNumber(row.quantity, { maximumFractionDigits: 0 })],
  ['Gross payment', (row) => formatCurrency(row.gross)],
  ['Charges', (row) => <ChargeDetails total={row.fees} settlementFee={row.fees}
    description="Fee recorded for this settlement." />],
  ['Cash change', (row) => formatCurrency(row.cash_change)],
  ['Effective (IST)', (row) => formatDateTime(row.effective_at)],
  ['Source', (row) => row.source],
];
