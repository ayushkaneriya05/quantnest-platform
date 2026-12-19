import { useCallback, useEffect, useRef, useState } from "react";
import { wsManager } from "@/shared/realtime/wsManager";
import { researchApi } from "@/shared/services/researchApi";
import { useNotifications } from "@/shared/hooks/useNotifications";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";

const MAX_CACHED_RUNS = 200;
const RECOVERY_DELAY_MS = 10000;

export const isResearchActive = (run) => ["PENDING", "RUNNING"].includes(run?.status);

function mergeResearchRun(current, run, full) {
  const merged = { ...current, ...run, ...(full ? { loadedRevision: run.revision } : {}) };
  // A progress update can carry an older saved text checkpoint than the socket's latest delta.
  if (isResearchActive(merged) && current?.partial_answer?.startsWith(run.partial_answer ?? "")) {
    merged.partial_answer = current.partial_answer;
  }
  return merged;
}

export function mergeResearchRuns(previous, incoming, full = true) {
  const records = new Map(previous.map((run) => [run.id, run]));
  for (const run of incoming) {
    const current = records.get(run.id);
    if (current && current.revision > run.revision) continue;
    records.set(run.id, mergeResearchRun(current, run, full));
  }
  return [...records.values()].sort((a, b) => a.id - b.id);
}


export function useResearchData(session, { trackAllowance = true } = {}) {
  const [allowance, setAllowance] = useState(null);
  const allowanceRequest = useRef(0);
  const refreshAllowance = useCallback(async () => {
    if (!trackAllowance) return;
    const revision = ++allowanceRequest.current;
    try { const response = await researchApi.allowance(); if (revision === allowanceRequest.current) setAllowance(response.data); }
    catch { /* Existing balance stays visible; admission remains authoritative. */ }
  }, [trackAllowance]);
  const [runs, setRuns] = useState([]);
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [activeRun, setActiveRun] = useState(null);
  const [nextPage, setNextPage] = useState(null);
  const { notify } = useNotifications();
  const generation = useRef(0);
  const activeRevision = useRef(0);
  const latestRecords = useRef(new Map());
  const oldestCursor = useRef(null);
  const sessionRef = useRef(session);
  sessionRef.current = session;

  const receive = useCallback((records, full = true, updateActive = true, visible = true) => {
    const accepted = records.filter((run) => !latestRecords.current.has(run.id) || (latestRecords.current.get(run.id).revision ?? 0) <= (run.revision ?? 0));
    if (accepted.some((run) => !isResearchActive(run) && isResearchActive(latestRecords.current.get(run.id)))) refreshAllowance();
    for (const run of accepted) {
      const current = latestRecords.current.get(run.id);
      latestRecords.current.delete(run.id);
      latestRecords.current.set(run.id, mergeResearchRun(current, run, full));
      while (latestRecords.current.size > MAX_CACHED_RUNS) {
        const oldestKey = latestRecords.current.keys().next().value;
        latestRecords.current.delete(oldestKey);
      }
    }
    if (visible) setRuns((previous) => mergeResearchRuns(previous, accepted, full));
    if (updateActive && accepted.length) {
      activeRevision.current += 1;
      setActiveRun((current) => {
        const active = accepted.find((run) => isResearchActive(run) && String(run.session) === String(sessionRef.current));
        return active || (accepted.some((run) => run.id === current?.id) ? null : current);
      });
    }
  }, [refreshAllowance]);
  const reload = useCallback(async (quiet = false, before = null) => {
    const current = generation.current;
    const activeVersion = activeRevision.current;
    try {
      const [response, active] = await Promise.all([
        session ? researchApi.runs(session, before ? { before } : {}) : { data: { results: [], next: null } },
        session ? researchApi.runs(session, { active: true }) : { data: { results: [] } },
      ]);
      if (current !== generation.current) return;
      receive(response.data.results, true, false);
      receive(active.data.results, true, false, false);
      if (activeVersion === activeRevision.current) {
        const record = active.data.results[0];
        const newest = record && latestRecords.current.get(record.id);
        const resolved = newest && newest.revision > record.revision ? newest : record;
        setActiveRun(isResearchActive(resolved) && String(resolved.session) === String(sessionRef.current) ? resolved : null);
      }
      if (before || oldestCursor.current == null) {
        const ids = response.data.results.map(run => run.id);
        oldestCursor.current = ids.length ? Math.min(...ids) : before;
        setNextPage(response.data.next ? oldestCursor.current : null);
      }
    } catch (error) {
      if (current === generation.current && !quiet) notify.error(getApiErrorMessage(error, "Could not load research"));
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, [notify, session, receive]);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;

  useEffect(() => {
    generation.current += 1;
    setLoading(true);
    setRuns([]);
    setNextPage(null);
    oldestCursor.current = null;
    reload();
    return () => { generation.current += 1; };
  }, [reload]);

  useEffect(() => {
    let disposed = false;
    const release = wsManager.acquire("/ws/research/", {
      onStatusChange: (_status, isConnected) => {
        if (!disposed) setConnected(isConnected);
      },
      onOpen: (reconnected) => {
        if (disposed) return;
        reloadRef.current(true);
        if (reconnected) refreshAllowance();
      },
      onMessage: (message) => {
        if (disposed || !message || typeof message !== "object") return;
        const run = message.run;
        if (!run?.id) return;
        const visible = !sessionRef.current || String(run.session) === String(sessionRef.current);
        if (message.type === "research.update") {
          receive([run], false, true, visible);
        } else if (message.type === "research.delta" && visible && run.partial_delta) {
          const existing = latestRecords.current.get(run.id);
          if (!isResearchActive(existing)) return;
          latestRecords.current.set(run.id, { ...existing, partial_answer: (existing.partial_answer || "") + run.partial_delta });
          setRuns((previous) => previous.map((item) => item.id === run.id && isResearchActive(item)
            ? { ...item, partial_answer: (item.partial_answer || "") + run.partial_delta } : item));
        }
      },
    });
    return () => {
      disposed = true;
      release();
    };
  }, [receive, refreshAllowance]);

  const visibleActive = session && String(activeRun?.session) === String(session) ? activeRun : null;
  const pendingResult = session && runs.findLast(run => String(run.session) === String(session)
    && run.status && !isResearchActive(run) && (run.loadedRevision ?? -1) < run.revision);
  const syncId = pendingResult?.id ?? (!connected ? visibleActive?.id : undefined);
  const targetRevision = pendingResult?.revision;

  useEffect(() => {
    if (!syncId) return;
    const controller = new AbortController();
    let timer;
    async function sync() {
      try {
        const { data } = await researchApi.run(syncId, { signal: controller.signal });
        if (controller.signal.aborted) return;
        receive([data]);
        if (!isResearchActive(data) && (targetRevision === undefined || data.revision >= targetRevision)) return;
      } catch { /* Retry a failed result fetch or continue recovery while disconnected. */ }
      if (!controller.signal.aborted) timer = setTimeout(sync, RECOVERY_DELAY_MS);
    }
    timer = setTimeout(sync, targetRevision === undefined ? RECOVERY_DELAY_MS : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [syncId, targetRevision, receive]);

  useEffect(() => {
    if (!trackAllowance) return;
    refreshAllowance();
    window.addEventListener("focus", refreshAllowance);
    return () => window.removeEventListener("focus", refreshAllowance);
  }, [refreshAllowance, trackAllowance]);
  useEffect(() => {
    if (!allowance?.period_end) return;
    const delay = new Date(allowance.period_end).getTime() - Date.now();
    const timer = setTimeout(refreshAllowance, Math.min(Math.max(1000, delay + 1000), 2147483647));
    return () => clearTimeout(timer);
  }, [allowance, refreshAllowance]);
  return { allowance, refreshAllowance, runs, receive, loading, connected, reload, activeRun: visibleActive, active: Boolean(visibleActive),
           hasMore: Boolean(nextPage), loadMore: () => reload(false, nextPage) };
}
