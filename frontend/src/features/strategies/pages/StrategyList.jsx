import { BrokerLabel } from "@/shared/components/BrokerLogo";
import RefreshButton from "@/shared/components/RefreshButton";
import WorkspaceState from "@/shared/components/WorkspaceState";
import Pagination from "@/shared/components/Pagination";
import { usePagination, useQueryState } from "@/shared/hooks/usePagination";
import PageTabs from "@/shared/components/PageTabs";
import { GlobalLoader, LoaderMark } from '@/shared/components/ui/global-loader';
import {useStableCallback} from "@/shared/hooks/useStableCallback";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
/**
 * Strategy List Page - displays all user strategies with CRUD actions
 */
import { useState, useEffect, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Card, CardContent, CardDescription, CardHeader, CardTitle
} from "@/shared/components/ui/card";
import { Button } from "@/shared/components/ui/button";
import { Badge } from "@/shared/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/components/ui/dialog";
import { Label } from "@/shared/components/ui/label";
import { Input } from "@/shared/components/ui/input";
import StrategyVersionSelect from "@/features/strategies/components/StrategyVersionSelect.jsx";
import { Switch } from "@/shared/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/components/ui/select";
import {
  Plus, Play, Pause, Archive, Copy,
  TrendingUp, Clock, Zap, Target, Edit, Trash2, TestTube,
  Sparkles, RotateCcw, FlaskConical, Rocket
} from 'lucide-react';
import { strategyApi } from '@/shared/services/strategyApi';
import { brokersApi } from '@/shared/services/brokersApi';
import api from '@/shared/services/api';
import { useNotifications } from '@/shared/hooks/useNotifications';
import { useSetPageActions } from '@/shared/hooks/useSetPageActions';
import { customConfirm } from '@/shared/components/ui/custom-dialog';
import { usePlatform } from '@/shared/context/platform';

const STATUS_CONFIG = {
  DRAFT: { label: 'Draft', className: 'bg-muted/15 text-muted-foreground border-border/30' },
  ACTIVE: { label: 'Active', className: "bg-success/15 text-success border-success/30" },
  PAUSED: { label: 'Paused', className: "bg-warning/15 text-warning border-warning/30" },
  ARCHIVED: { label: 'Archived', className: "bg-loss/15 text-loss border-loss/30" },
};

const STRATEGY_TYPE_ICONS = {
  INTRADAY: Clock,
  POSITIONAL: TrendingUp,
  SWING: Target,
  SCALPING: Zap,
};

const TYPE_COLORS = {
  INTRADAY: "text-brand bg-brand/10",
  POSITIONAL: "text-success bg-success/10",
  SWING: "text-warning bg-warning/10",
  SCALPING: "text-brand bg-brand/10",
};

export default function StrategyList() {
  const handleCreate = useStableCallback(() => {
    navigate("/strategies/create");
  });

  const fetchStrategies = useStableCallback(async (refreshSummary = true) => {
    const generation = ++request.current;
    setLoading(true);
    setError("");
    try {
      const data = await strategyApi.getAll({
        page,
        page_size: pageSize,
        ...(filter !== 'all' ? { status: filter.toUpperCase() } : {}),
        ...(search.trim() ? { search: search.trim() } : {}),
      });
      if (generation !== request.current) return;
      setStrategies(data.results); setMetadata(data); accept(data);
      if (refreshSummary || !summaryLoaded.current) {
        const counts = await strategyApi.summary();
        if (generation === request.current) { setSummary(counts); summaryLoaded.current = true; }
      }
    } catch (error) {
      if (generation === request.current) setError(getApiErrorMessage(error, "Failed to load strategies"));
    } finally {
      if (generation === request.current) setLoading(false);
    }
  });

  const navigate = useNavigate();
  const { executionScopes } = usePlatform();
  const { notify } = useNotifications();
  const [strategies, setStrategies] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useQueryState("status", 'all', { namespace: "", replace: false });
  const [search, setSearch] = useQueryState("search", "", { namespace: "", replace: true });
  const { page, pageSize, setPage, setPageSize, accept } = usePagination(JSON.stringify([filter, search]));
  const [metadata, setMetadata] = useState({ count: 0 });
  const [summary, setSummary] = useState({ total: 0, statuses: {} });
  const request = useRef(0);
  const summaryLoaded = useRef(false);
  const [deployingId, setDeployingId] = useState(null);
  const [liveDeployOpen, setLiveDeployOpen] = useState(false);
  const [liveDeployStrategy, setLiveDeployStrategy] = useState(null);
  const [selectedBroker, setSelectedBroker] = useState(null);
  const [allocationAmount, setAllocationAmount] = useState("");

  const [versions, setVersions] = useState([]);
  const [selectedVersion, setSelectedVersion] = useState("");
  const [paperDeployOpen, setPaperDeployOpen] = useState(false);
  const [paperDeployStrategy, setPaperDeployStrategy] = useState(null);
  const [newAllocationAmount, setNewAllocationAmount] = useState(100000);
  const [chargeProfiles, setChargeProfiles] = useState([]);
  const [paperSlippagePct, setPaperSlippagePct] = useState("0");
  const [paperChargeProfile, setPaperChargeProfile] = useState("");
  const [paperIncludeCharges, setPaperIncludeCharges] = useState(true);

  const [deleteConflictOpen, setDeleteConflictOpen] = useState(false);
  const [conflictedStrategy, setConflictedStrategy] = useState(null);



  useEffect(() => {
    const timer = setTimeout(() => fetchStrategies(false), search ? 250 : 0);
    const guard = request;
    return () => { clearTimeout(timer); guard.current++; };
  }, [fetchStrategies, page, pageSize, filter, search]);

  // Set page actions in header
  const pageActions = useMemo(() => (
    <div className="flex items-center gap-2"><RefreshButton onClick={() => fetchStrategies()} label="Refresh strategies" loading={loading} /><Button variant="default" onClick={handleCreate}  size="sm">
      <Plus className="h-4 w-4 mr-2" />
      New Strategy
    </Button></div>
  ), [handleCreate, fetchStrategies, loading]);

  useSetPageActions(pageActions);

  const handleEdit = (id) => {
    navigate(`/strategies/${id}/edit`);
  };

  const handleBacktest = (id) => {
    navigate(`/backtests/setup?strategy=${id}`);
  };

  const loadBrokerOptions = async () => {
    const params = { resource: "broker-accounts", is_verified: true };
    const active = await api.get("/common/choices/", { params: { ...params, is_active: true } });
    const choices = active.data.results.length ? active.data.results :
      (await api.get("/common/choices/", { params })).data.results;
    setSelectedBroker(choices[0] || null);
    return choices;
  };

  const openPaperDeploy = async (strategy) => {
    try {
      setDeployingId(strategy.id);
      const [data, profileResponse] = await Promise.all([
        strategyApi.getVersions(strategy.id),
        brokersApi.getChargeProfiles().catch(() => ({ data: [] })),
      ]);
      const fetchedVersions = data.results;
      const profiles = profileResponse.data;
      setVersions(fetchedVersions);
      setSelectedVersion(fetchedVersions.length > 0 ? fetchedVersions[0].id.toString() : "");
      setChargeProfiles(profiles);
      const defaultProfile = profiles.find((profile) => profile.is_default) || profiles[0];
      setPaperChargeProfile(defaultProfile ? String(defaultProfile.id) : "");
      setPaperSlippagePct("0");
      setPaperIncludeCharges(true);

      setNewAllocationAmount(100000);
      setPaperDeployStrategy(strategy);
      setPaperDeployOpen(true);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to load paper deployment data"));
    } finally {
      setDeployingId(null);
    }
  };

  const handleConfirmPaperDeploy = async () => {
    if (!paperDeployStrategy) return;
    try {
      setDeployingId(paperDeployStrategy.id);
      const payload = {};
      if (selectedVersion) payload.versionId = selectedVersion;
      payload.allocationAmount = newAllocationAmount;
      payload.slippagePct = Number(paperSlippagePct || 0);
      payload.chargeProfile = paperChargeProfile;
      payload.includeCharges = paperIncludeCharges;
      await strategyApi.deployPaper(paperDeployStrategy.id, payload);
      setPaperDeployOpen(false);
      setPaperDeployStrategy(null);
      await fetchStrategies();
      navigate('/paper');
    } catch (error) {
      notify.error(getApiErrorMessage(error, 'Failed to deploy to paper trading'));
    } finally {
      setDeployingId(null);
    }
  };

  const openLiveDeploy = async (strategy) => {
    try {
      setDeployingId(strategy.id);
      const brokers = await loadBrokerOptions();
      if (!brokers.length) {
        notify.error('Connect and verify a broker account before deploying live');
        return;
      }
      setLiveDeployStrategy(strategy);
      setAllocationAmount("");

      const vData = await strategyApi.getVersions(strategy.id);
      const fetchedVersions = vData.results;
      setVersions(fetchedVersions);
      setSelectedVersion(fetchedVersions.length > 0 ? fetchedVersions[0].id.toString() : "");

      setLiveDeployOpen(true);
    } catch (error) {
      notify.error(getApiErrorMessage(error, 'Failed to load live deployment data'));
    } finally {
      setDeployingId(null);
    }
  };

  const handleConfirmLiveDeploy = async () => {
    if (!liveDeployStrategy) return;
    try {
      setDeployingId(liveDeployStrategy.id);
      await strategyApi.deployLive(
        liveDeployStrategy.id,
        {
          brokerCredential: selectedBroker ? Number(selectedBroker.value) : null,
          allocationAmount,
          versionId: selectedVersion || undefined,
        },
      );
      setLiveDeployOpen(false);
      setLiveDeployStrategy(null);
      await fetchStrategies();
      navigate('/live/strategies');
    } catch (error) {
      notify.error(getApiErrorMessage(error, 'Failed to deploy to live trading'));
    } finally {
      setDeployingId(null);
    }
  };

  const handleClone = async (id) => {
    try {
      await strategyApi.clone(id);
      notify.success('Strategy cloned successfully');
      fetchStrategies();
    } catch (error) {
      notify.error(getApiErrorMessage(error, 'Failed to clone strategy'));
    }
  };

  const handleActivate = async (id) => {
    try {
      await strategyApi.activate(id);
      fetchStrategies();
    } catch (error) {
      const message = getApiErrorMessage(error, 'Failed to activate strategy');
      if (error?.response?.status === 409) notify.warning(message);
      else notify.error(message);
    }
  };

  const handlePause = async (id) => {
    try {
      await strategyApi.pause(id);
      fetchStrategies();
    } catch (error) {
      const message = getApiErrorMessage(error, 'Cannot pause strategy');
      if (error?.response?.status === 409) notify.warning(message);
      else notify.error(message);
    }
  };

  const handleArchive = async (id) => {
    try {
      await strategyApi.archive(id);
      fetchStrategies();
    } catch (error) {
      const message = getApiErrorMessage(error, 'Failed to archive strategy');
      if (error?.response?.status === 409) notify.warning(message);
      else notify.error(message);
    }
  };



  const handleUnarchive = async (id) => {
    try {
      await strategyApi.unarchive(id);
      fetchStrategies();
    } catch (error) {
      const message = getApiErrorMessage(error, 'Failed to unarchive strategy');
      if (error?.response?.status === 409) notify.warning(message);
      else notify.error(message);
    }
  };

  const handleDelete = async (strategy) => {
    const confirmed = await customConfirm('Are you sure you want to delete this strategy? This cannot be undone.');
    if (!confirmed) return;
    try {
      await strategyApi.delete(strategy.id);
      notify.success('Strategy deleted');
      fetchStrategies();
    } catch (error) {
      if (error?.response?.status === 409) {
        setConflictedStrategy(strategy);
        setDeleteConflictOpen(true);
      } else {
        notify.error(getApiErrorMessage(error, 'Failed to delete strategy'));
      }
    }
  };

  const handleArchiveInstead = async () => {
    if (!conflictedStrategy) return;
    try {
      await strategyApi.archive(conflictedStrategy.id);
      setDeleteConflictOpen(false);
      fetchStrategies();
    } catch (error) {
      notify.error(getApiErrorMessage(error, 'Failed to archive strategy'));
    }
  };

  const handleHaltAndArchive = async () => {
    if (!conflictedStrategy) return;
    try {
      await strategyApi.haltAndArchive(conflictedStrategy.id);
      setDeleteConflictOpen(false);
      fetchStrategies();
    } catch (error) {
      const message = getApiErrorMessage(error, 'Failed to halt and archive');
      if (error?.response?.status === 409) notify.warning(message);
      else notify.error(message);
    }
  };

  if (error) return <div className="page-content"><WorkspaceState error={error} onRetry={() => fetchStrategies()} /></div>;
  const filterCounts = { all: summary.total, ...Object.fromEntries(Object.entries(summary.statuses).map(([key, value]) => [key.toLowerCase(), value])) };

  return (
    <div className="page-content">
      {/* Filters */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <PageTabs appearance="outline" label="Strategy status" value={filter} onValueChange={setFilter} items={['all', 'draft', 'active', 'paused', 'archived'].map(value => ({ value, label: value.charAt(0).toUpperCase() + value.slice(1), count: filterCounts[value] || undefined }))} />
        <Input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search strategies by name..."
          aria-label="Search strategies"
          className="w-full sm:w-64"
        />
      </div>

      {/* Strategy Grid */}
      {loading ? (
        <div className="flex flex-col justify-center items-center py-16 gap-3">
          <GlobalLoader text="Loading strategies..." />
        </div>
      ) : strategies.length === 0 ? (
        <Card className="bg-card/40 border-border/80">
          <CardContent className="py-16 text-center">
            <div className="p-3 rounded-2xl bg-brand/10 w-fit mx-auto mb-3">
              <Sparkles className="h-10 w-10 text-brand" />
            </div>
            <h3 className="text-lg font-semibold text-foreground mb-1">
              {filter === 'all' ? 'No strategies yet' : `No ${filter} strategies`}
            </h3>
            <p className="text-muted-foreground text-sm max-w-sm mx-auto">
              {filter === 'all'
                ? 'Create your first algorithmic trading strategy to get started. Define entry rules, full-position exits, and position sizing.'
                : `You don't have any ${filter} strategies. Try changing the filter.`}
            </p>
            {filter === 'all' && (
              <Button variant="default" onClick={handleCreate} className="mt-4">
                <Plus className="h-4 w-4 mr-2" />
                Create Your First Strategy
              </Button>
            )}
          </CardContent>
        </Card>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
          {strategies.map((strategy) => {
            const TypeIcon = STRATEGY_TYPE_ICONS[strategy.strategy_type] || TrendingUp;
            const typeColor = TYPE_COLORS[strategy.strategy_type] || 'text-muted-foreground bg-muted/10';
            const statusConfig = STATUS_CONFIG[strategy.status] || STATUS_CONFIG.DRAFT;

            return (
              <Card
                key={strategy.id}
                role="button"
                tabIndex={0}
                aria-label={`Open strategy ${strategy.name}`}
                className="bg-card/40 border-border/80 hover:border-border hover:bg-card/60 transition-all duration-200 cursor-pointer group focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => handleEdit(strategy.id)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    handleEdit(strategy.id);
                  }
                }}
              >
                <CardHeader className="pb-3">
                  <div className="flex justify-between items-start">
                    <div className="flex items-center gap-3 min-w-0">
                      <div className={`p-2 rounded-lg shrink-0 ${typeColor}`}>
                        <TypeIcon className="h-5 w-5" />
                      </div>
                      <div className="min-w-0">
                        <CardTitle className="text-foreground text-base truncate group-hover:text-brand transition-colors">
                          {strategy.name}
                        </CardTitle>
                        <CardDescription className="text-xs text-muted-foreground">
                          {strategy.market_type} • {strategy.exchange}
                        </CardDescription>
                      </div>
                    </div>
                    <Badge variant="outline" className={`${statusConfig.className} text-xs shrink-0 ml-2`}>
                      {statusConfig.label}
                    </Badge>
                  </div>
                </CardHeader>
                <CardContent className="pt-0">
                  <p className="text-sm text-muted-foreground line-clamp-2 mb-3 min-h-[2.5rem]">
                    {strategy.description || 'No description added'}
                  </p>

                  {/* Tags */}
                  {strategy.tags?.length > 0 && (
                    <div className="flex flex-wrap gap-1 mb-3">
                      {strategy.tags.slice(0, 3).map(tag => (
                        <Badge key={tag.id} variant="outline" className="text-xs border-border/80 text-muted-foreground bg-secondary/30">
                          {tag.name}
                        </Badge>
                      ))}
                      {strategy.tags.length > 3 && (
                        <Badge variant="outline" className="text-xs border-border/80 text-muted-foreground">
                          +{strategy.tags.length - 3}
                        </Badge>
                      )}
                    </div>
                  )}

                  {/* Actions */}
                  <div className="flex gap-1 pt-3 border-t border-border/80" onClick={e => e.stopPropagation()}>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => handleEdit(strategy.id)}
                      className="w-8 p-0"
                      title="Edit strategy"
                      aria-label={`Edit ${strategy.name}`}
                    >
                      <Edit className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => handleClone(strategy.id)}
                      className="w-8 p-0"
                      title="Clone strategy"
                      aria-label={`Clone ${strategy.name}`}
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => handleBacktest(strategy.id)}
                      className="w-8 p-0"
                      title="Backtest strategy"
                      aria-label={`Backtest ${strategy.name}`}
                    >
                      <TestTube className="h-3.5 w-3.5" />
                    </Button>
                    {executionScopes.includes('paper') && strategy.status === 'ACTIVE' && strategy.paper_trading_enabled && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => openPaperDeploy(strategy)}
                        className="w-8 p-0"
                        title="Deploy to paper trading"
                        aria-label={`Deploy ${strategy.name} to paper trading`}
                        disabled={deployingId === strategy.id}
                      >
                        {deployingId === strategy.id ? <LoaderMark className="h-3.5 w-3.5" /> : <FlaskConical className="h-3.5 w-3.5" />}
                      </Button>
                    )}
                    {executionScopes.includes('live') && strategy.status === 'ACTIVE' && strategy.live_trading_enabled && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => openLiveDeploy(strategy)}
                        className="w-8 p-0"
                        title="Deploy to connected broker"
                        aria-label={`Deploy ${strategy.name} to connected broker`}
                        disabled={deployingId === strategy.id}
                      >
                        <Rocket className="h-3.5 w-3.5" />
                      </Button>
                    )}
                    {strategy.status === 'DRAFT' && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleActivate(strategy.id)}
                        className="w-8 p-0"
                        title="Activate strategy"
                        aria-label={`Activate ${strategy.name}`}
                      >
                        <Play className="h-3.5 w-3.5" />
                      </Button>
                    )}
                    {strategy.status === 'ACTIVE' && (
                      <>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => handlePause(strategy.id)}
                          className="w-8 p-0"
                          title="Pause strategy"
                          aria-label={`Pause ${strategy.name}`}
                        >
                          <Pause className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => handleArchive(strategy.id)}
                          className="w-8 p-0"
                          title="Archive strategy"
                          aria-label={`Archive ${strategy.name}`}
                        >
                          <Archive className="h-3.5 w-3.5" />
                        </Button>
                      </>
                    )}
                    {strategy.status === 'PAUSED' && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleActivate(strategy.id)}
                        className="w-8 p-0"
                        title="Resume strategy"
                        aria-label={`Resume ${strategy.name}`}
                      >
                        <Play className="h-3.5 w-3.5" />
                      </Button>
                    )}
                    {strategy.status === 'ARCHIVED' && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleUnarchive(strategy.id)}
                        className="w-8 p-0"
                        title="Unarchive strategy"
                        aria-label={`Unarchive ${strategy.name}`}
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                      </Button>
                    )}
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => handleDelete(strategy)}
                      className="w-8 p-0 ml-auto"
                      title="Delete strategy"
                      aria-label={`Delete ${strategy.name}`}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}

      <Pagination {...metadata} page={page} pageSize={pageSize} loading={loading} onPageChange={setPage} onPageSizeChange={setPageSize} label="Strategy pages" />

      <Dialog open={liveDeployOpen} onOpenChange={setLiveDeployOpen}>
        <DialogContent className="max-h-[calc(100dvh_-_2rem)] overflow-y-auto bg-background border-border text-foreground sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Deploy Strategy Live</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <div className="break-words text-sm text-muted-foreground">
              {liveDeployStrategy
                ? `Choose the connected broker account for ${liveDeployStrategy.name}.`
                : "Choose a broker account."}
            </div>
            <div className="space-y-2">
              <Label className="text-foreground">Connected Broker</Label>
              <Select renderOption={(option) => <BrokerLabel broker={option.broker_name}>{option.label}</BrokerLabel>} resource="broker-accounts" filters={{ is_verified: true }} value={selectedBroker?.value || ""} onValueChange={(_, option) => setSelectedBroker(option)}>
                <SelectTrigger className="bg-card border-border text-foreground">
                  <SelectValue placeholder="Select broker account" />
                </SelectTrigger>
                <SelectContent className="bg-card border-border text-foreground" />
              </Select>
              {["KOTAK_NEO", "ANGEL"].includes(selectedBroker?.broker_name) && (
                <p className="text-xs text-muted-foreground">
                  {selectedBroker.broker_name === "ANGEL" ? "Angel One" : "Kotak Neo"} converts market requests to protected limit orders. Orders can remain open or fill partially.
                </p>
              )}
              {selectedBroker?.broker_name === "ZERODHA" && (
                <p className="text-xs text-muted-foreground">
                  Zerodha applies automatic market protection. Kite may restrict some option orders to limit orders.
                </p>
              )}
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="space-y-2">
                <Label className="text-foreground">Allocated capital (₹)</Label>
                <Input type="number" min="0.01" step="0.01"
                  value={allocationAmount} onChange={(event) => setAllocationAmount(event.target.value)}
                  className="bg-card border-border text-foreground" placeholder="50000" />
              </div>
              <div className="space-y-2">
                <Label className="text-foreground">Strategy Version</Label>
                <StrategyVersionSelect filters={{ strategy_id: liveDeployStrategy?.id }} value={selectedVersion} onValueChange={setSelectedVersion}>
                  <SelectTrigger className="bg-card border-border text-foreground">
                    <SelectValue placeholder="Select version" />
                  </SelectTrigger>
                  <SelectContent className="bg-card border-border text-foreground">
                    {versions.map((v) => (
                      <SelectItem key={v.id} value={v.id.toString()} data={v}>
                        Version {v.version_number}
                      </SelectItem>
                    ))}
                    {versions.length === 0 && (
                      <SelectItem value="none" disabled>No versions found</SelectItem>
                    )}
                  </SelectContent>
                </StrategyVersionSelect>
              </div>

            </div>
            <p className="text-xs text-muted-foreground">
              One deployment per strategy and broker account. To change the version on this account, manage the existing deployment. New entries require both allocated capital and broker margin.
            </p>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              className=""
              onClick={() => setLiveDeployOpen(false)}
            >
              Cancel
            </Button>
            <Button variant="success"

              onClick={handleConfirmLiveDeploy}
              disabled={
                !selectedBroker
                || deployingId === liveDeployStrategy?.id
                || !selectedVersion || !(Number(allocationAmount) > 0)
              }
            >
              {deployingId === liveDeployStrategy?.id ? (
                <LoaderMark className="h-4 w-4 mr-2" />
              ) : (
                <Rocket className="h-4 w-4 mr-2" />
              )}
              Deploy Live
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Paper Deploy Modal */}
      <Dialog open={paperDeployOpen} onOpenChange={setPaperDeployOpen}>
        <DialogContent className="max-h-[calc(100dvh_-_2rem)] overflow-y-auto bg-background border-border text-foreground sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Deploy Strategy to Paper Trading</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <div className="break-words text-sm text-muted-foreground">
              {paperDeployStrategy
                ? `Choose the version for ${paperDeployStrategy.name}.`
                : "Choose version."}
            </div>
            <div className="space-y-3">
              <div className="space-y-2">
                <Label className="text-foreground">Allocated capital (₹)</Label>
                <Input type="number" min="0.01" step="0.01"
                  value={newAllocationAmount} onChange={(event) => setNewAllocationAmount(event.target.value)}
                  className="bg-card border-border text-foreground" />
                <p className="text-xs text-muted-foreground">
                  Capital comes from your Paper wallet. Each strategy version has its own deployment and balance.
                  Add funds in Paper Trading → Wallet before deploying.
                </p>
              </div>

              <div className="space-y-2">
                <Label className="text-foreground">Strategy Version</Label>
                <StrategyVersionSelect filters={{ strategy_id: paperDeployStrategy?.id }} value={selectedVersion} onValueChange={setSelectedVersion}>
                  <SelectTrigger className="bg-card border-border text-foreground">
                    <SelectValue placeholder="Select version" />
                  </SelectTrigger>
                  <SelectContent className="bg-card border-border text-foreground">
                    {versions.map((v) => (
                      <SelectItem key={v.id} value={v.id.toString()} data={v}>
                        Version {v.version_number}
                      </SelectItem>
                    ))}
                    {versions.length === 0 && (
                      <SelectItem value="none" disabled>No versions found</SelectItem>
                    )}
                  </SelectContent>
                </StrategyVersionSelect>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 border-t border-border pt-4">
                <div className="space-y-2">
                  <Label className="text-foreground">Slippage (%)</Label>
                  <Input
                    type="number"
                    min="0"
                    max="100"
                    step="0.0001"
                    value={paperSlippagePct}
                    onChange={(event) => setPaperSlippagePct(event.target.value)}
                    className="bg-card border-border text-foreground"
                  />
                </div>
                <div className="space-y-2">
                  <Label className="text-foreground">Charge Profile</Label>
                  <Select resource="charge-profiles"
                    value={paperChargeProfile || "none"}
                    onValueChange={(value) => setPaperChargeProfile(value === "none" ? "" : value)}
                    disabled={!paperIncludeCharges || chargeProfiles.length === 0}
                  >
                    <SelectTrigger className="bg-card border-border text-foreground">
                      <SelectValue placeholder="No profile available" />
                    </SelectTrigger>
                    <SelectContent className="bg-card border-border text-foreground">
                      {chargeProfiles.map((profile) => (
                        <SelectItem key={profile.id} value={String(profile.id)}>
                          {profile.name}{profile.is_default ? " (Default)" : ""}
                        </SelectItem>
                      ))}
                      {!chargeProfiles.length && <SelectItem value="none">No profile available</SelectItem>}
                    </SelectContent>
                  </Select>
                </div>
                <div className="sm:col-span-2 flex items-center justify-between rounded-md border border-border px-3 py-2">
                  <div>
                    <Label className="text-foreground">Include transaction charges</Label>
                    <p className="text-xs text-muted-foreground">Apply brokerage, taxes, and fees to realized P&amp;L.</p>
                  </div>
                  <Switch checked={paperIncludeCharges} onCheckedChange={setPaperIncludeCharges} />
                </div>
                {!chargeProfiles.length && (
                  <p className="col-span-2 text-xs text-warning">
                    No charge profiles are configured, so paper fees and taxes will be zero.
                  </p>
                )}
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              className=""
              onClick={() => setPaperDeployOpen(false)}
            >
              Cancel
            </Button>
            <Button variant="default"

              onClick={handleConfirmPaperDeploy}
              disabled={deployingId === paperDeployStrategy?.id || !selectedVersion || !(Number(newAllocationAmount) > 0)}
            >
              {deployingId === paperDeployStrategy?.id ? (
                <LoaderMark className="h-4 w-4 mr-2" />
              ) : (
                <FlaskConical className="h-4 w-4 mr-2" />
              )}
              Deploy Paper
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete Conflict Modal */}
      <Dialog open={deleteConflictOpen} onOpenChange={setDeleteConflictOpen}>
        <DialogContent className="bg-background border-border text-foreground">
          <DialogHeader>
            <DialogTitle>Cannot Delete Strategy</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">
              The strategy &quot;{conflictedStrategy?.name}&quot; has active deployment records or associated trade data. Deleting it would break historical consistency.
            </p>
            <p className="text-sm text-muted-foreground">
              Consider archiving this strategy instead to hide it from your main view.
            </p>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              className=""
              onClick={() => setDeleteConflictOpen(false)}
            >
              Cancel
            </Button>
            <Button
              variant="destructive-outline"

              onClick={handleHaltAndArchive}
            >
              Halt & Archive
            </Button>
            <Button
              className=""
              onClick={handleArchiveInstead}
            >
              Archive Instead
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
