import PropTypes from "prop-types";
import { useQueryState } from "@/shared/hooks/usePagination";
import RefreshButton from "@/shared/components/RefreshButton";
import WorkspaceState from "@/shared/components/WorkspaceState";
import { GlobalLoader } from '@/shared/components/ui/global-loader';
import PageTabs from "@/shared/components/PageTabs";
import { useEffect, useState } from "react";
import { Activity, BarChart3, Briefcase, TrendingUp, Receipt } from "lucide-react";

import { Card, CardContent } from "@/shared/components/ui/card";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { usePageActions } from "@/shared/context/pageActions";
import { useLiveTradingData } from "@/features/live/hooks/useLiveTradingData.js";
import { liveTradingApi } from "@/shared/services/liveTradingApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import { customConfirm } from "@/shared/components/ui/custom-dialog";
import LivePortfolioSummary from "@/features/live/components/LivePortfolioSummary.jsx";
import LivePositionsAnalysis from "@/features/live/components/LivePositionsAnalysis.jsx";
import LiveOrdersAnalysis from "@/features/live/components/LiveOrdersAnalysis.jsx";
import LivePerformance from "@/features/live/components/LivePerformance.jsx";
import LiveTradesAnalysis from "@/features/live/components/LiveTradesAnalysis.jsx";
import LiveSyncStatus from "@/features/live/components/LiveSyncStatus.jsx";
import PositionDriftBanner from "@/features/live/components/PositionDriftBanner.jsx";

const tabs = [
  { id: "portfolio", label: "Overview", icon: Briefcase },
  { id: "positions", label: "Positions", icon: TrendingUp },
  { id: "orders", label: "Orders", icon: Activity },
  { id: "trades", label: "Trades", icon: Receipt },
  { id: "performance", label: "Performance", icon: BarChart3 },
];

const LIVE_PORTFOLIO_TAB_ITEMS = tabs.map(({ id, label, icon }) => ({ value: id, label, icon }));

function LivePortfolioHeader({ activeTab, onTabChange, isConnected, refreshing, onRefresh }) {
  return (
    <div className="flex min-w-0 w-full items-center gap-2">
      <PageTabs className="flex-1" label="Live portfolio sections" value={activeTab} onValueChange={onTabChange} items={LIVE_PORTFOLIO_TAB_ITEMS} />
      <div className="ml-auto"><LiveSyncStatus isConnected={isConnected} /></div>
      <RefreshButton onClick={onRefresh} label="Refresh live trading data" disabled={refreshing} loading={refreshing} />
    </div>
  );
}
LivePortfolioHeader.propTypes = {
  activeTab: PropTypes.string.isRequired,
  onTabChange: PropTypes.func.isRequired,
  isConnected: PropTypes.bool.isRequired,
  refreshing: PropTypes.bool,
  onRefresh: PropTypes.func.isRequired,
};

export default function LivePortfolio() {
  const { notify } = useNotifications();
  const { setPageHeader, clearPageHeader } = usePageActions();
  const [activeTab, setActiveTab] = useQueryState("section", "portfolio", { resetPage: false });
  const data = useLiveTradingData({ includePortfolio: true, activeTab, notify });
  const { refresh: handleRefresh } = data;
  const [closingPositionId, setClosingPositionId] = useState(null);
  const [cancellingOrderId, setCancellingOrderId] = useState(null);
  const [driftRefreshKey, setDriftRefreshKey] = useState(0);

  const handleClosePosition = async (position) => {
    const confirmed = await customConfirm(
      `Submit a reduce-only market exit order for ${position.quantity} ${position.instrument_symbol} (${position.side})? Broker execution confirms asynchronously.`,
      `Close ${position.instrument_symbol}?`,
      "Close position",
    );
    if (!confirmed) return;
    try {
      setClosingPositionId(position.id);
      await liveTradingApi.closePosition(position.id);
      notify.success(`Market close requested for ${position.instrument_symbol}`);
      await data.loadData(false);
      setDriftRefreshKey((k) => k + 1);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to close live position"));
    } finally {
      setClosingPositionId(null);
    }
  };

  const handleCancelOrder = async (order) => {
    const confirmed = await customConfirm(
      `Request broker cancellation for order #${order.id} (${order.side} ${order.quantity} ${order.instrument_symbol})?`,
      "Cancel live order?",
      "Cancel order",
    );
    if (!confirmed) return;
    try {
      setCancellingOrderId(order.id);
      await liveTradingApi.cancelOrder(order.id);
      notify.success(`Cancellation requested for order #${order.id}`);
      await data.loadData(false);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to cancel live order"));
    } finally {
      setCancellingOrderId(null);
    }
  };

  useEffect(() => {
    setPageHeader(
      <LivePortfolioHeader
        activeTab={activeTab}
        onTabChange={setActiveTab}
        isConnected={data.isConnected}
        refreshing={data.refreshing}
        onRefresh={handleRefresh}
      />
    );
  }, [activeTab, setActiveTab, data.isConnected, data.refreshing, handleRefresh, setPageHeader]);
  useEffect(() => clearPageHeader, [clearPageHeader]);

  const content = data.error ? <WorkspaceState error={data.error} onRetry={data.refresh} /> : data.loading ? (
    <Card className="border-border bg-card/60">
      <CardContent className="py-12 text-center text-muted-foreground"><GlobalLoader inline text="Loading live trading data…" /></CardContent>
    </Card>
  ) : (
    <>
      <PositionDriftBanner refreshKey={driftRefreshKey} />
      {activeTab === "portfolio" && <LivePortfolioSummary summary={data.summary} />}
      {activeTab === "positions" && (
        <LivePositionsAnalysis
          positions={data.positions.results}
          summary={data.positionsSummary}
          allocationFilter={data.positionAllocation}
          onAllocationChange={data.filterPositions}
          onClosePosition={handleClosePosition}
          closingPositionId={closingPositionId}
          pagination={data.positions} loading={data.listLoading} onPageSizeChange={data.positionPages.setPageSize}
          onPageChange={data.positionPages.setPage}
        />
      )}
      {activeTab === "orders" && (
        <LiveOrdersAnalysis
          orders={data.orders.results}
          summary={data.ordersSummary}
          allocationFilter={data.orderAllocation}
          onAllocationChange={data.filterOrderAllocation}
          statusFilter={data.orderStatus}
          onStatusChange={data.filterOrders}
          onCancelOrder={handleCancelOrder}
          cancellingOrderId={cancellingOrderId}
          pagination={data.orders} loading={data.listLoading} onPageSizeChange={data.orderPages.setPageSize}
          onPageChange={data.orderPages.setPage}
        />
      )}
      {activeTab === "performance" && <LivePerformance summary={data.summary || {}} />}
      {activeTab === "trades" && <LiveTradesAnalysis
        trades={data.trades.results}
        pagination={data.trades} loading={data.listLoading} onPageSizeChange={data.tradePages.setPageSize}
        summary={data.tradesSummary}
        allocationFilter={data.tradeAllocation}
        onAllocationChange={data.filterTrades}
        onPageChange={data.tradePages.setPage}
      />}
    </>
  );

  return <div className="page-content">{content}</div>;
}
