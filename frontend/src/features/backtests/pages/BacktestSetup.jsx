import { LoaderMark } from '@/shared/components/ui/global-loader';
import { formatNumber, formatDateInput } from "@/shared/utils/formatters";
/**
 * BacktestSetup — Professional backtest configuration form.
 * Step-grouped wizard-style layout with strategy info preview.
 */
import { useState, useEffect, useMemo, useCallback } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/shared/components/ui/card";
import { Button } from "@/shared/components/ui/button";
import { Input } from "@/shared/components/ui/input";
import { Label } from "@/shared/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/components/ui/select";
import { DatePicker } from "@/shared/components/ui/date-picker";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import {
  Play,
  Settings,
  Calendar,
  DollarSign,
  Info,
  ChevronLeft,
  Layers,
  Clock,
} from "lucide-react";
import { format } from "date-fns";
import { backtestApi } from "@/shared/services/backtestApi";
import { strategyApi } from "@/shared/services/strategyApi";
import { brokersApi } from "@/shared/services/brokersApi";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { useSetPageActions } from "@/shared/hooks/useSetPageActions";
import { Switch } from "@/shared/components/ui/switch";

/* ─── Step Indicator ─── */

/* ─── Date Duration Helper ─── */
function dateDuration(start, end) {
  if (!start || !end) return null;
  const s = new Date(start);
  const e = new Date(end);
  const diffMs = e - s;
  if (diffMs <= 0) return null;
  const days = Math.floor(diffMs / 86400000);
  if (days < 30) return `${days} day${days !== 1 ? "s" : ""}`;
  const months = Math.floor(days / 30);
  const remainDays = days % 30;
  let str = `${months} month${months !== 1 ? "s" : ""}`;
  if (remainDays > 0) str += `, ${remainDays}d`;
  return str;
}

export default function BacktestSetup() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { notify } = useNotifications();
  const [strategies, setStrategies] = useState([]);
  const [loading, setLoading] = useState(false);
  const [estimate, setEstimate] = useState(null);

  const preSelectedStrategy = searchParams.get("strategy") || "";

  const [formData, setFormData] = useState({
    name: "",
    strategy: preSelectedStrategy,
    start_date: "2024-01-01",
    end_date: formatDateInput(new Date()),
    initial_capital: 100000,
    slippage_pct: 0.05,
    charge_profile: "",
    include_charges: true,
  });

  const [chargeProfiles, setChargeProfiles] = useState([]);
  const defaultChargeProfile = chargeProfiles.find((profile) => profile.is_default);
  const chargeProfileId = formData.charge_profile || (defaultChargeProfile ? String(defaultChargeProfile.id) : "");

  const fetchChargeProfiles = useCallback(async () => {
    try {
      const res = await brokersApi.getChargeProfiles();
      setChargeProfiles(res.data);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to load charge profiles"));
    }
  }, [notify]);

  useEffect(() => { fetchChargeProfiles(); }, [fetchChargeProfiles]);
  useEffect(() => {
    let active = true;
    if (!formData.strategy) { setStrategies([]); return undefined; }
    strategyApi.getById(formData.strategy).then(strategy => {
      if (!active) return;
      setStrategies([strategy]);
      setFormData(current => ({ ...current, name: current.name || `${strategy.name} - Backtest ${new Date().getFullYear()}` }));
    }).catch(error => { if (active) notify.error(getApiErrorMessage(error, "Could not load strategy.")); });
    return () => { active = false; };
  }, [formData.strategy, notify]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!formData.strategy || !formData.start_date || !formData.end_date) {
      notify.error("Please fill all required fields");
      return;
    }
    if (!formData.name.trim()) {
      notify.error("Please enter a backtest name");
      return;
    }
    if (formData.include_charges && !chargeProfileId) {
      notify.error("Please select a charge profile.");
      return;
    }

    if (!(Number(formData.initial_capital) > 0) || !Number.isFinite(Number(formData.slippage_pct)) || Number(formData.slippage_pct) < 0) {
      notify.error("Enter a positive initial capital and valid non-negative slippage.");
      return;
    }

    try {
      setLoading(true);
      const payload = {
        ...formData,
        initial_capital: Number(formData.initial_capital),
        slippage_pct: Number(formData.slippage_pct),
        charge_profile:
          formData.include_charges && chargeProfileId
            ? chargeProfileId
            : null,
      };
      if (!estimate) {
        const preview = await backtestApi.estimateRun(payload);
        setEstimate(preview.data);
        return;
      }
      const response = await backtestApi.createRun({...payload, estimate_token:estimate.token});
      notify.success("Backtest created! Initializing simulation…");
      await backtestApi.startRun(response.data.id);
      navigate(`/backtests/results/${response.data.id}`);
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Failed to create backtest"));
    } finally {
      setLoading(false);
    }
  };

  const handleChange = (field, value) => {
    setEstimate(null);
    setFormData((current) => ({ ...current, [field]: value }));
  };

  /* Selected strategy info */
  const selectedStrategy = useMemo(
    () => strategies.find((s) => s.id.toString() === formData.strategy),
    [formData.strategy, strategies],
  );

  const duration = dateDuration(formData.start_date, formData.end_date);

  useSetPageActions(
    <Button
      variant="outline"
      size="sm"
      onClick={() => navigate("/backtests")}
      className=""
    >
      <ChevronLeft className="h-4 w-4 mr-2" />
      Back to List
    </Button>,
  );

  return (
    <div className="page-content">

      <form onSubmit={handleSubmit} className="space-y-3">
        {estimate && <Card><CardHeader><CardTitle>Review workload before confirming</CardTitle></CardHeader><CardContent className="space-y-2"><p>{formatNumber(estimate.instrument_candles, { minimumFractionDigits: 0 })} instrument-candles including warmup · {estimate.credits === null ? 'Unmetered usage' : <>{estimate.credits} credit{estimate.credits === 1 ? '' : 's'}</>}</p><p className="text-sm text-muted-foreground">{estimate.definition} For public plans, successful runs use the reviewed credits; failed or cancelled runs restore them automatically.</p>{estimate.warnings?.length > 0 && <details className="text-sm"><summary className="cursor-pointer text-warning">Current contract details will be used where historical terms are unavailable</summary><ul className="mt-2 max-h-40 space-y-1 overflow-y-auto pl-4 list-disc text-muted-foreground">{estimate.warnings.map((warning, index) => <li key={`${index}-${warning}`}>{warning}</li>)}</ul></details>}<Button variant="outline" type="button" onClick={()=>setEstimate(null)}>Recalculate preview</Button></CardContent></Card>}
        {/* ── STEP 1: Strategy & Period ── */}
        <div className="grid md:grid-cols-2 gap-3">
          <Card className="bg-card/50 border-border backdrop-blur-sm">
            <CardHeader className="pb-4">
              <CardTitle className="text-base text-foreground flex items-center gap-2">
                <Settings className="h-4 w-4 text-brand" />
                Strategy Selection
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="space-y-2">
                <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                  Strategy *
                </Label>
                <Select resource="strategies"
                  value={formData.strategy}
                  onValueChange={(value) => handleChange("strategy", value)}
                >
                  <SelectTrigger className="bg-secondary/80 border-border">
                    <SelectValue placeholder="Select a strategy" />
                  </SelectTrigger>
                  <SelectContent className="bg-secondary border-border text-foreground">
                    {strategies.map((strategy) => (
                      <SelectItem
                        key={strategy.id}
                        value={strategy.id.toString()}
                      >
                        {strategy.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                  Backtest Name *
                </Label>
                <Input
                  value={formData.name}
                  onChange={(e) => handleChange("name", e.target.value)}
                  placeholder="e.g., Mean Reversion - Q1 2024"
                  className="bg-secondary/80 border-border text-foreground focus:ring-brand"
                />
              </div>

              {/* Strategy Info Card */}
              {selectedStrategy && (
                <div className="rounded-lg border border-brand/20 bg-brand/5 p-3 space-y-2">
                  <div className="flex items-center gap-2">
                    <Layers className="h-3.5 w-3.5 text-brand" />
                    <span className="text-xs font-semibold text-brand uppercase tracking-wider">
                      Strategy Info
                    </span>
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-xs">
                    <div>
                      <span className="text-muted-foreground">Type: </span>
                      <span className="text-foreground">
                        {selectedStrategy.strategy_type || "—"}
                      </span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Market: </span>
                      <span className="text-foreground">
                        {selectedStrategy.market_type || "—"}
                      </span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Exchange: </span>
                      <span className="text-foreground">
                        {selectedStrategy.exchange || "—"}
                      </span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Status: </span>
                      <span className="text-foreground">
                        {selectedStrategy.status || "—"}
                      </span>
                    </div>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          <Card className="bg-card/50 border-border backdrop-blur-sm">
            <CardHeader className="pb-4">
              <CardTitle className="text-base text-foreground flex items-center gap-2">
                <Calendar className="h-4 w-4 text-brand" />
                Timeframe & Data
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-2">
                  <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                    Start Date *
                  </Label>
                  <DatePicker
                    date={
                      formData.start_date
                        ? new Date(formData.start_date + "T00:00:00")
                        : null
                    }
                    setDate={(date) =>
                      handleChange(
                        "start_date",
                        date ? format(date, "yyyy-MM-dd") : "",
                      )
                    }
                  />
                </div>
                <div className="space-y-2">
                  <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                    End Date *
                  </Label>
                  <DatePicker
                    date={
                      formData.end_date
                        ? new Date(formData.end_date + "T00:00:00")
                        : null
                    }
                    setDate={(date) =>
                      handleChange(
                        "end_date",
                        date ? format(date, "yyyy-MM-dd") : "",
                      )
                    }
                  />
                </div>
              </div>
              {duration && (
                <div className="flex items-center gap-2 text-xs text-brand">
                  <Clock className="h-3.5 w-3.5" />
                  <span className="font-medium">Period: {duration}</span>
                </div>
              )}
              {/* Snapshot behavior note (subtle) */}
              <div className="flex gap-2 p-2.5 rounded-lg bg-secondary/40 border border-border/50">
                <Info className="h-3.5 w-3.5 text-muted-foreground mt-0.5 shrink-0" />
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  Rules, schedules (including daily square-off), and risk settings
                  come from the saved strategy snapshot.
                </p>
              </div>
            </CardContent>
          </Card>
        </div>

        {/* ── STEP 2: Capital & Costs ── */}
        <Card className="bg-card/50 border-border backdrop-blur-sm">
          <CardHeader className="pb-4">
            <CardTitle className="text-base text-foreground flex items-center gap-2">
              <DollarSign className="h-4 w-4 text-success" />
              Capital & Transaction Costs
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid md:grid-cols-3 gap-3">
              <div className="space-y-2">
                <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                  Initial Capital (₹)
                </Label>
                <Input
                  type="number"
                  min="1"
                  value={formData.initial_capital}
                  onChange={(e) =>
                    handleChange("initial_capital", e.target.value === "" ? "" : Number(e.target.value))
                  }
                  className="bg-secondary/80 border-border text-foreground font-mono"
                />
              </div>
              <div className="space-y-2">
                <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                  Slippage (%)
                </Label>
                <Input
                  type="number"
                  min="0"
                  step="0.01"
                  value={formData.slippage_pct}
                  onChange={(e) =>
                    handleChange("slippage_pct", e.target.value === "" ? "" : Number(e.target.value))
                  }
                  className="bg-secondary/80 border-border text-foreground font-mono"
                />
              </div>
              <div className="space-y-2">
                <Label className="text-muted-foreground text-xs uppercase tracking-wider font-semibold">
                  Charge Profile
                </Label>
                <Select resource="charge-profiles"
                  value={chargeProfileId}
                  onValueChange={(value) => {
                    if (value) handleChange("charge_profile", value);
                  }}
                  disabled={!formData.include_charges}
                >
                  <SelectTrigger className="bg-secondary/80 border-border">
                    <SelectValue placeholder="Select charge profile" />
                  </SelectTrigger>
                  <SelectContent className="bg-secondary border-border text-foreground">
                    {chargeProfiles.map((p) => (
                      <SelectItem key={p.id} value={p.id.toString()}>
                        {p.name} {p.is_default && "(Default)"}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {formData.include_charges && !chargeProfileId && (
                  <p className="text-xs text-warning">
                    Choose a charge profile or turn off charges before launching.
                  </p>
                )}
              </div>
              <div className="space-y-2 flex items-center justify-between col-span-full mt-2 pt-4 border-t border-border">
                <div className="space-y-0.5">
                  <Label className="text-sm font-semibold text-foreground">
                    Include Charges
                  </Label>
                  <p className="text-xs text-muted-foreground">
                    Apply simulated transaction costs to PnL
                  </p>
                </div>
                <Switch
                  checked={formData.include_charges}
                  onCheckedChange={(checked) =>
                    handleChange("include_charges", checked)
                  }
                />
              </div>
            </div>
          </CardContent>
        </Card>

        {/* ── STEP 3: Launch ── */}
        <div className="flex flex-col items-center gap-3 pt-2">
          <Button variant="default"
            type="submit"
            disabled={loading || !formData.strategy || !formData.name.trim() || (formData.include_charges && !chargeProfileId)}
            className="font-bold disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {loading ? (
              <><LoaderMark className="h-4 w-4" /><span>{estimate ? 'Starting simulation…' : 'Preparing historical workload…'}</span></>
            ) : (
              <>
                <Play className="h-4 w-4 mr-2 fill-current" />
                {estimate ? "Confirm and start simulation" : "Preview workload and credits"}
              </>
            )}
          </Button>
          {loading && !estimate && <p role="status" className="text-xs text-muted-foreground text-center max-w-md">The first derivative preview discovers expired contracts and loads missing underlying history. Later previews reuse that data.</p>}
          <p className="text-[11px] text-muted-foreground max-w-md text-center">
            A strategy snapshot will be created automatically. Changes to the
            live strategy after launch will not affect this run.
          </p>
        </div>
      </form>
    </div>
  );
}
