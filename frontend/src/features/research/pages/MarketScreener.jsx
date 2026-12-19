import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Play, Plus, Save, SlidersHorizontal } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Card, CardContent } from "@/shared/components/ui/card";
import { Input } from "@/shared/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/components/ui/select";
import { useStrategySpecification } from "@/shared/context/EnumsContext";
import { researchApi } from "@/shared/services/researchApi";
import { tradingTerminalApi } from "@/features/terminal/services/tradingTerminalApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import ExpressionEditor from "@/features/strategies/components/ExpressionEditor";
import ResearchUniverse from "@/features/research/components/ResearchUniverse";
import ResearchEvidence from "@/features/research/components/ResearchEvidence";
import { useResearchData } from "@/features/research/hooks/useResearchData";
import { appendScreenCondition, screenFilters, screenFromSaved, screenPresets } from "@/features/research/screenConditions";
import { useSetPageActions } from "@/shared/hooks/useSetPageActions";
import { useNotifications } from "@/shared/hooks/useNotifications";
import WorkspaceState from "@/shared/components/WorkspaceState";

const emptySelection = () => new Map();
const newUniverse = (catalog = []) => ({
  source: catalog.length ? "catalog" : "manual",
  stock_universe: catalog[0]?.key || null,
  strategy_id: null,
  watchlist_id: null,
  instruments: [],
});
const newScreen = defaults => ({ ...defaults, condition: { op: "all", args: [] } });

export default function MarketScreener() {
  const { notify } = useNotifications();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const session = params.get("session");
  const [schema, setSchema] = useState(null);
  const [universe, setUniverse] = useState(null);
  const [screen, setScreen] = useState(null);
  const [name, setName] = useState("Market screen");
  const [savedTitle, setSavedTitle] = useState("");
  const [loadedSession, setLoadedSession] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [selection, setSelection] = useState(emptySelection);
  const { enums, comparisonNode, operandOptions, operators, loading: metadataLoading,
    error: metadataError, refreshEnums } = useStrategySpecification();
  const { runs, receive, active, connected, loading } = useResearchData(session, { trackAllowance: false });
  const run = session ? runs.filter(item => item.mode === "SCREEN" && String(item.session) === session).at(-1) : null;
  const loadingResult = run?.status === "COMPLETED" && (run.loadedRevision ?? -1) < run.revision;
  const ready = !busy && !active && !metadataLoading && !metadataError && Boolean(schema && screen && universe)
    && loadedSession === session && !error;
  const hasCondition = screen?.condition?.op === "compare" || Boolean(screen?.condition?.args?.length);
  const hasUniverse = Boolean(universe?.stock_universe || universe?.strategy_id || universe?.watchlist_id || universe?.instruments.length);
  const screenOperators = useMemo(() => ({
    ...operators,
    default_timeframe: screen?.timeframe,
    source_roles: [],
    allowed_operands: operandOptions?.filter(item => item.allowed_in.screen).map(item => item.value) || [],
  }), [operators, operandOptions, screen?.timeframe]);

  useEffect(() => {
    let disposed = false;
    researchApi.schema().then(({ data }) => {
      if (disposed) return;
      setSchema(data);
      setScreen(previous => previous || newScreen(data.defaults));
      setUniverse(previous => previous || newUniverse(data.stock_universes));
    }).catch(failure => { if (!disposed) setError(getApiErrorMessage(failure, "Could not load screener settings")); });
    return () => { disposed = true; };
  }, []);

  useEffect(() => {
    if (!session) return;
    let disposed = false;
    setError("");
    researchApi.session(session).then(({ data }) => {
      if (disposed) return;
      const context = data.context;
      setName(data.title);
      setSavedTitle(data.title);
      setScreen(screenFromSaved(context.screen));
      setUniverse({
        source: context.stock_universe ? "catalog" : "manual",
        stock_universe: context.stock_universe || null,
        strategy_id: context.strategy_id || null,
        watchlist_id: context.watchlist_id || null,
        watchlist_name: context.watchlist_name,
        instruments: context.strategy_id || context.watchlist_id ? [] : context.instruments || [],
      });
      setLoadedSession(session);
    }).catch(failure => { if (!disposed) setError(getApiErrorMessage(failure, "Could not restore this screen")); });
    return () => { disposed = true; };
  }, [session]);

  useEffect(() => setSelection(emptySelection()), [session, run?.id]);

  function context() {
    return {
      strategy_id: universe.strategy_id,
      watchlist_id: universe.watchlist_id,
      stock_universe: universe.stock_universe || null,
      instrument_ids: universe.instruments.map(item => item.id),
      screen,
      timeframe: screen.timeframe,
    };
  }

  async function submit(execute) {
    if (!ready || !hasCondition || !hasUniverse || (!execute && !name.trim())) return;
    setBusy(true);
    try {
      if (execute) {
        const { data } = await researchApi.start({ ...context(), request_id: crypto.randomUUID(), mode: "SCREEN",
          prompt: name.trim() || "Market screen", ...(session ? { session: Number(session) } : {}) });
        receive([data]);
        setParams({ session: String(data.session) });
        setSavedTitle(name.trim() || "Market screen");
      } else {
        const values = { title: name.trim(), context: context() };
        const { data } = session ? await researchApi.updateSession(session, values) :
          await researchApi.createSession({ ...values, kind: "SCREEN" });
        setSavedTitle(data.title);
        setParams({ session: String(data.id) });
        notify.success("Screen saved.");
      }
    } catch (failure) {
      notify.error(getApiErrorMessage(failure, execute ? "Could not run screen" : "Could not save screen"));
    } finally {
      setBusy(false);
    }
  }

  function selectResult(id, row) {
    setSelection(previous => {
      const next = new Map(previous);
      if (next.has(id)) next.delete(id);
      else next.set(id, row);
      return next;
    });
  }

  async function addToWatchlist() {
    setBusy(true);
    let added = 0;
    try {
      for (const row of selection.values()) {
        await tradingTerminalApi.addToWatchlist(row.ticker);
        added += 1;
      }
      notify.success(`Added ${added} to your Terminal watchlist.`);
    } catch (failure) {
      notify.error(getApiErrorMessage(failure, `Added ${added} before the watchlist update stopped.`));
    } finally {
      setBusy(false);
    }
  }

  const pageActions = useMemo(() => <Select resource="screens" value={session || "new"} disabled={!schema || busy || active}
    onValueChange={(id, option) => {
      setParams(id === "new" ? {} : { session: id });
      if (id === "new") {
        setName("Market screen");
        setError("");
        setSavedTitle("");
        setLoadedSession(null);
        setUniverse(newUniverse(schema.stock_universes));
        setScreen(newScreen(schema.defaults));
      } else setSavedTitle(option?.title || "");
    }}>
    <SelectTrigger aria-label="Saved screens" className="w-48 sm:w-64"><SelectValue placeholder="Saved screens" /></SelectTrigger>
    <SelectContent searchPlaceholder="Search saved screens">
      <SelectItem persistent value="new">New screen</SelectItem>
      {session && savedTitle && <SelectItem value={session}>{savedTitle}</SelectItem>}
    </SelectContent>
  </Select>, [session, savedTitle, setParams, schema, busy, active]);
  useSetPageActions(pageActions);

  if (metadataLoading || metadataError) return <WorkspaceState loading={metadataLoading}
    error={metadataError ? "Could not load the rule specification." : ""} onRetry={refreshEnums} />;
  if (!schema || !universe || !screen) return <WorkspaceState loading={!error} error={error} />;
  const canSubmit = ready && hasCondition && hasUniverse;
  const canUseResults = !busy && selection.size > 0 && run?.status === "COMPLETED";

  function addCondition(condition) {
    setScreen(previous => ({ ...previous, condition: appendScreenCondition(previous.condition, condition) }));
  }

  return <div className="page-content space-y-3 text-foreground">
    <Card><CardContent className="space-y-3 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Input aria-label="Screen name" className="w-72 max-w-full" value={name} maxLength={160} disabled={!ready}
          onChange={event => setName(event.target.value)} />
        <div className="flex gap-2">
          <Button variant="outline" disabled={!canSubmit || !name.trim()} onClick={() => submit(false)}><Save className="h-4 w-4" /> Save screen</Button>
          <Button disabled={!canSubmit} onClick={() => submit(true)}><Play className="h-4 w-4" /> Run screen</Button>
        </div>
      </div>
      <div className="grid items-start gap-3 md:grid-cols-[minmax(0,1fr)_11rem_auto]">
        <ResearchUniverse value={universe} onChange={setUniverse} disabled={!ready} stockUniverses={schema.stock_universes} />
        <Select value={screen.timeframe} onValueChange={timeframe => setScreen({ ...screen, timeframe })} disabled={!ready}>
          <SelectTrigger aria-label="Default timeframe"><SelectValue /></SelectTrigger>
          <SelectContent>{enums.CandleTimeframe.map(item => <SelectItem key={item.value} value={item.value}>{item.label}</SelectItem>)}</SelectContent>
        </Select>
        <Select value="" disabled={!ready} onValueChange={key => {
          const preset = screenPresets.find(item => item.key === key);
          if (!preset) return;
          setScreen({ timeframe: preset.timeframe, condition: { op: "all",
            args: preset.filters.map(filter => screenFilters.find(item => item.key === filter).condition()) }});
        }}>
          <SelectTrigger aria-label="Load a screen preset"><SlidersHorizontal className="h-4 w-4 shrink-0" /><SelectValue placeholder="Load preset" /></SelectTrigger>
          <SelectContent>{screenPresets.map(item => <SelectItem key={item.key} value={item.key}>{item.label}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
        <h2 className="text-sm font-semibold">Filters</h2>
        <Select value="" disabled={!ready} onValueChange={key => {
          const filter = screenFilters.find(item => item.key === key);
          if (filter) addCondition(filter.condition());
        }}>
          <SelectTrigger aria-label="Add a ready-made filter" className="w-52"><Plus className="h-4 w-4 shrink-0" /><SelectValue placeholder="Add filter" /></SelectTrigger>
          <SelectContent>{screenFilters.map(item => <SelectItem key={item.key} value={item.key}>{item.label}</SelectItem>)}</SelectContent>
        </Select>
      </div>
      {hasCondition ? <fieldset disabled={!ready}>
        <ExpressionEditor node={screen.condition} operators={screenOperators} ruleType="ENTRY"
          onChange={condition => setScreen(previous => ({ ...previous, condition }))} />
      </fieldset> : <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        <p>Add a filter or compare any two completed-candle inputs.</p>
        <Button variant="outline" size="sm" disabled={!ready} onClick={() => addCondition(comparisonNode())}>Custom condition</Button>
      </div>}
      {hasCondition && <Button variant="ghost" size="sm" disabled={!ready}
        onClick={() => setScreen(previous => ({ ...previous, condition: { op: "all", args: [] } }))}>Clear filters</Button>}
      {error && <p role="alert" className="text-sm text-loss">{error}</p>}
    </CardContent></Card>
    {loading && session && !run && <WorkspaceState loading />}
    {run && <Card><CardContent className="space-y-3 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <p role="status" className="text-sm text-muted-foreground">{loadingResult ? "Loading saved results…" : run.progress_message || run.status}</p>
          {active && <span className="text-xs text-muted-foreground">{connected ? "Live updates" : "Reconnecting to live updates"}</span>}
        </div>
        <div className="flex flex-wrap gap-2">
          {["PENDING", "RUNNING"].includes(run.status) && <Button size="sm" variant="outline" onClick={async () => {
            try { const { data } = await researchApi.cancel(run.id); receive([data]); } catch (failure) { notify.error(getApiErrorMessage(failure)); }
          }}>Cancel scan</Button>}
          {selection.size > 0 && <>
            <Button size="sm" variant="outline" disabled={!canUseResults} onClick={addToWatchlist}>Add to watchlist</Button>
            <Button size="sm" disabled={!canUseResults} onClick={() => navigate(`/research?${new URLSearchParams({
              source: String(run.id), stocks: [...selection.keys()].join(","),
            })}`)}>Ask AI ({selection.size})</Button>
          </>}
        </div>
      </div>
      {run.error_message && <p role="alert" className="text-sm text-loss">{run.error_message}</p>}
      {run.evidence?.map(item => <ResearchEvidence key={`${run.id}-${item.evidence_id}`} evidence={item} enums={enums}
        selected={[...selection.keys()]} onSelect={selectResult} screen />)}
    </CardContent></Card>}
  </div>;
}
