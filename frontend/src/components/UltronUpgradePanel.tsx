import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  BookOpen,
  KeyRound,
  CircleDot,
  Cpu,
  Eye,
  FileCode2,
  Grid2x2,
  Lock,
  MousePointerClick,
  Play,
  RotateCcw,
  Search,
  ShieldAlert,
  Square,
  Timer,
  Trash2,
} from 'lucide-react';

export type ExecutionMode = 'dry-run' | 'background' | 'drive' | 'guide';
export type DriftMode = 'sensitive' | 'standard' | 'controller';

interface ClockMetric {
  count: number;
  p50: number;
  p95: number;
  last: number;
}

interface ReviewState {
  review_id: string;
  action: string;
  reason: string;
  risk: string;
  needs_hand: boolean;
  picture_data_url?: string;
  marker?: { x?: number; y?: number; w?: number; h?: number };
  wrote_preview?: string;
  long_text?: string;
  scrolled_to_bottom: boolean;
  settle_remaining_ms: number;
  decision: string | null;
}

interface DoctorState {
  gpu?: { available: boolean; name?: string; vram_total_mb?: number; vram_free_mb?: number; gpu_util_pct?: number };
  ollama?: { running: boolean; models: string[]; ps: string[] };
  nvidia_api_key_present?: boolean;
  keep_local?: boolean;
  mode?: ExecutionMode;
  asr?: { preferred: string; onnx_asr_installed: boolean; faster_whisper_installed: boolean; available_profiles: string[] };
}

interface WorkflowSpec {
  name: string;
  trigger: string;
  app: string;
  steps: Array<Record<string, unknown>>;
}

interface AutomationRule {
  rule_id: string;
  name: string;
  enabled: boolean;
  trigger_kind: 'cron' | 'interval' | 'folder_watch' | 'window_focus' | 'clipboard_pattern';
  trigger_spec: Record<string, unknown>;
  target_kind: 'workflow' | 'pilot_goal' | 'mode_switch';
  target_spec: Record<string, unknown>;
}

interface SemanticHit {
  item_id: string;
  kind: string;
  title: string;
  body: string;
  score: number;
  method: string;
}

interface KeySlot {
  env: string;
  label: string;
  url: string;
  required: boolean;
  present: boolean;
}

interface RollbackItem {
  batch_id: string;
  label: string;
  total_bytes: number;
  count: number;
  restored: boolean;
}

interface Props {
  baseUrl?: string;
  getHeaders?: (extra?: Record<string, string>) => Record<string, string>;
  onStatusToast?: (msg: string) => void;
}

const MODE_DESCRIPTIONS: Record<ExecutionMode, { label: string; hint: string }> = {
  drive: { label: 'Drive', hint: 'Real pointer & Win32 input with takeover guard' },
  background: { label: 'Background', hint: 'UIA & PostMessageW inside window without cursor steal' },
  guide: { label: 'Guide', hint: 'Draw visual arrows, boxes & answer cards only' },
  'dry-run': { label: 'Dry-Run', hint: 'Resolve refs & preview plan without acting' },
};

const CLOCK_LABELS: Array<{ key: string; label: string }> = [
  { key: 'observation', label: 'Observation' },
  { key: 'transport', label: 'Transport' },
  { key: 'inference', label: 'Inference' },
  { key: 'line', label: 'Line Gen' },
  { key: 'dispatch', label: 'Dispatch' },
  { key: 'app_response', label: 'App React' },
  { key: 'feedback', label: 'Feedback' },
];

export const UltronUpgradePanel: React.FC<Props> = ({ baseUrl = '', getHeaders, onStatusToast }) => {
  const [tab, setTab] = useState<'control' | 'automate' | 'workflows' | 'keys' | 'clocks'>('control');
  const [mode, setMode] = useState<ExecutionMode>('drive');
  const [driftMode, setDriftMode] = useState<DriftMode>('standard');
  const [keepLocal, setKeepLocal] = useState(false);
  const [privateIso, setPrivateIso] = useState(false);
  const [taskGoal, setTaskGoal] = useState('');
  const [taskState, setTaskState] = useState<{ active: boolean; status?: string; turn?: number; summary?: string }>({ active: false });
  const [review, setReview] = useState<ReviewState | null>(null);
  const [numbersOn, setNumbersOn] = useState(false);
  const [asrProfile, setAsrProfile] = useState('faster-whisper-base.en');
  const [asrProfiles, setAsrProfiles] = useState<string[]>(['faster-whisper-base.en', 'faster-whisper-tiny.en', 'parakeet-tdt-0.6b-v3', 'canary-180m-flash']);
  const [clocks, setClocks] = useState<Record<string, ClockMetric>>({});
  const [doctor, setDoctor] = useState<DoctorState | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowSpec[]>([]);
  const [appNotes, setAppNotes] = useState<Record<string, string[]>>({});
  const [noteApp, setNoteApp] = useState('');
  const [noteBody, setNoteBody] = useState('');

  // Automation v2 states
  const [rules, setRules] = useState<AutomationRule[]>([]);
  const [clipWatch, setClipWatch] = useState(false);
  const [macroRec, setMacroRec] = useState<{ recording: boolean; event_count: number }>({ recording: false, event_count: 0 });
  const [macroName, setMacroName] = useState('');
  const [ruleName, setRuleName] = useState('');
  const [ruleTrigger, setRuleTrigger] = useState<AutomationRule['trigger_kind']>('interval');
  const [ruleSpecVal, setRuleSpecVal] = useState('300');
  const [ruleGoal, setRuleGoal] = useState('');
  const [semQuery, setSemQuery] = useState('');
  const [semHits, setSemHits] = useState<SemanticHit[]>([]);
  const [rollbacks, setRollbacks] = useState<RollbackItem[]>([]);
  const [keySlots, setKeySlots] = useState<KeySlot[]>([]);
  const [keyDrafts, setKeyDrafts] = useState<Record<string, string>>({});
  const [errorMsg, setErrorMsg] = useState('');

  const api = useCallback(
    async <T,>(path: string, init?: RequestInit): Promise<T> => {
      const hdrs = getHeaders ? getHeaders({ 'Content-Type': 'application/json' }) : { 'Content-Type': 'application/json' };
      const res = await fetch(`${baseUrl}/v1/ultron/v2${path}`, {
        headers: hdrs,
        ...init,
      });
      if (!res.ok) {
        const err = await res.text();
        throw new Error(err || `HTTP ${res.status}`);
      }
      return res.json() as Promise<T>;
    },
    [baseUrl, getHeaders],
  );

  const notify = useCallback(
    (msg: string) => {
      setErrorMsg('');
      onStatusToast?.(msg);
    },
    [onStatusToast],
  );

  const refreshState = useCallback(async () => {
    try {
      const [st, mac] = await Promise.all([
        api<{
          mode: ExecutionMode;
          keep_local: boolean;
          task: { active: boolean; status?: string; turn?: number; summary?: string };
          asr: { preferred: string; available_profiles: string[] };
          overlay: { review: ReviewState | null; numbers: unknown[] };
        }>('/state'),
        api<{ recording: boolean; event_count: number }>('/macro/status'),
      ]);
      setMode(st.mode);
      setKeepLocal(st.keep_local);
      setTaskState(st.task || { active: false });
      setReview(st.overlay?.review ?? null);
      setNumbersOn((st.overlay?.numbers?.length ?? 0) > 0);
      setMacroRec(mac);
      if (st.asr) {
        setAsrProfile(st.asr.preferred);
        setAsrProfiles(st.asr.available_profiles);
      }
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : 'Unable to reach v2 runtime');
    }
  }, [api]);

  const refreshAll = useCallback(async () => {
    try {
      const [tel, doc, wf, notes, autoData, rbData, keysData] = await Promise.all([
        api<{ clocks_ms: Record<string, ClockMetric> }>('/telemetry'),
        api<DoctorState>('/doctor'),
        api<{ workflows: WorkflowSpec[] }>('/workflows'),
        api<{ notes: Record<string, string[]> }>('/app-notes'),
        api<{ rules: AutomationRule[]; clipboard_watch: boolean }>('/automations'),
        api<{ checkpoints: RollbackItem[] }>('/rollback'),
        api<{ slots: KeySlot[] }>('/keys'),
      ]);
      setClocks(tel.clocks_ms || {});
      setDoctor(doc);
      setWorkflows(wf.workflows || []);
      setAppNotes(notes.notes || {});
      setRules(autoData.rules || []);
      setClipWatch(Boolean(autoData.clipboard_watch));
      setRollbacks(rbData.checkpoints || []);
      setKeySlots(keysData.slots || []);
    } catch {
      // Transient polling errors surfaced via refreshState
    }
  }, [api]);

  useEffect(() => {
    void refreshState();
    void refreshAll();
    const id = window.setInterval(() => {
      void refreshState();
    }, 1200);
    return () => window.clearInterval(id);
  }, [refreshState, refreshAll]);

  const updateRuntimeMode = async (nextMode: ExecutionMode, nextDrift = driftMode, nextLocal = keepLocal, nextPriv = privateIso) => {
    try {
      await api('/mode', {
        method: 'POST',
        body: JSON.stringify({
          mode: nextMode,
          drift_mode: nextDrift,
          keep_local: nextLocal,
          private_isolate: nextPriv,
        }),
      });
      setMode(nextMode);
      setDriftMode(nextDrift);
      setKeepLocal(nextLocal);
      setPrivateIso(nextPriv);
      notify(`Mode set to ${nextMode}`);
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : 'Mode update failed');
    }
  };

  const handleStartTask = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!taskGoal.trim()) return;
    try {
      const res = await api<{ instant?: boolean; action?: string; run_id?: string }>('/task/run', {
        method: 'POST',
        body: JSON.stringify({ goal: taskGoal.trim(), max_turns: 8 }),
      });
      notify(res.instant ? `Quick command: ${res.action}` : `Started Pilot run ${res.run_id ?? ''}`);
      await refreshState();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Task failed');
    }
  };

  const handleStopTask = async () => {
    try {
      await api('/task/stop', { method: 'POST' });
      notify('Pilot halted');
      await refreshState();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Stop failed');
    }
  };

  const handleReviewRespond = async (verdict: 'allow' | 'deny' | 'stop') => {
    if (!review) return;
    try {
      await api(`/review/${review.review_id}/respond`, {
        method: 'POST',
        body: JSON.stringify({ verdict, source: 'ui' }),
      });
      await refreshState();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Confirmation failed');
    }
  };

  const handleToggleNumbers = async () => {
    try {
      await api('/overlay/numbers', {
        method: 'POST',
        body: JSON.stringify({ action: numbersOn ? 'hide' : 'show' }),
      });
      await refreshState();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Number overlay failed');
    }
  };

  const handleAddNote = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!noteApp.trim() || !noteBody.trim()) return;
    try {
      await api('/app-notes', {
        method: 'POST',
        body: JSON.stringify({ app: noteApp.trim(), note: noteBody.trim() }),
      });
      setNoteBody('');
      await refreshAll();
      notify(`Saved preference for ${noteApp.trim()}`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not save app note');
    }
  };

  const handleCreateRule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ruleName.trim() || !ruleGoal.trim()) return;
    const trigger_spec: Record<string, unknown> =
      ruleTrigger === 'interval'
        ? { seconds: Number(ruleSpecVal) || 300 }
        : ruleTrigger === 'cron'
          ? { expr: ruleSpecVal || '0 9 * * *' }
          : ruleTrigger === 'folder_watch'
            ? { path: ruleSpecVal || '~/Downloads', glob: '*' }
            : ruleTrigger === 'window_focus'
              ? { match: ruleSpecVal || 'code.exe' }
              : { regex: ruleSpecVal || 'https?://' };
    try {
      await api('/automations', {
        method: 'POST',
        body: JSON.stringify({
          name: ruleName.trim(),
          trigger_kind: ruleTrigger,
          trigger_spec,
          target_kind: 'pilot_goal',
          target_spec: { goal: ruleGoal.trim(), max_turns: 6 },
        }),
      });
      setRuleName('');
      setRuleGoal('');
      await refreshAll();
      notify('Automation trigger created');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not create automation');
    }
  };

  const handleMacroToggle = async () => {
    try {
      if (!macroRec.recording) {
        await api('/macro/start', { method: 'POST' });
        notify('Recording mouse & keyboard demo cleanly...');
      } else {
        const res = await api<{ steps: unknown[] }>('/macro/stop', {
          method: 'POST',
          body: JSON.stringify({
            workflow_name: macroName.trim() || `Macro ${new Date().toLocaleTimeString()}`,
            save: true,
          }),
        });
        setMacroName('');
        await refreshAll();
        notify(`Compiled ${res.steps.length} workflow steps`);
      }
      await refreshState();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Macro recorder error');
    }
  };

  const handleSemanticSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!semQuery.trim()) return;
    try {
      await api('/semantic/reindex', { method: 'POST' });
      const res = await api<{ results: SemanticHit[] }>(`/semantic/search?q=${encodeURIComponent(semQuery.trim())}`);
      setSemHits(res.results || []);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Semantic search failed');
    }
  };

  return (
    <section
      data-ui="ultron-desktop-v2"
      aria-label="Ultron Desktop Runtime v2 Controls"
      className="flex flex-col gap-3 rounded-xl bg-[var(--color-surface)] p-4 text-[var(--color-text)] shadow-sm ring-1 ring-[var(--color-border)]"
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <MousePointerClick className="h-4 w-4 text-[var(--color-accent)]" aria-hidden="true" />
          <h2 className="font-[family-name:var(--font-display)] text-sm font-semibold tracking-wide">
            Desktop Runtime v2
          </h2>
        </div>
        <div role="tablist" aria-label="Runtime sections" className="flex flex-wrap gap-1 rounded-lg bg-[var(--color-bg-secondary)] p-1">
          {(['control', 'automate', 'workflows', 'keys', 'clocks'] as const).map((t) => (
            <button
              key={t}
              type="button"
              role="tab"
              aria-selected={tab === t}
              onClick={() => {
                setTab(t);
                if (t !== 'control') void refreshAll();
              }}
              className={`rounded-md px-2.5 py-1 text-xs font-medium capitalize transition-opacity focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)] ${
                tab === t
                  ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
                  : 'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]'
              }`}
            >
              {t}
            </button>
          ))}
        </div>
      </header>

      {errorMsg && (
        <div role="alert" className="rounded-lg bg-[color-mix(in_srgb,var(--color-error)_12%,transparent)] px-3 py-2 text-xs text-[var(--color-error)]">
          {errorMsg}
        </div>
      )}

      {review && review.decision === null && (
        <div
          role="dialog"
          aria-label="Action Confirmation Gate"
          className="flex flex-col gap-2.5 rounded-lg bg-[var(--color-bg-secondary)] p-3 ring-1 ring-[var(--color-accent-amber)]"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 shrink-0 text-[var(--color-accent-amber)]" aria-hidden="true" />
              <div>
                <p className="text-xs font-semibold">Confirm {review.risk.toUpperCase()} Action</p>
                <p className="text-xs text-[var(--color-text-secondary)]">{review.reason}</p>
              </div>
            </div>
            {review.needs_hand && (
              <span className="rounded bg-[var(--color-accent-amber-subtle)] px-1.5 py-0.5 font-[family-name:var(--font-hud)] text-[10px] font-medium text-[var(--color-accent-amber)]">
                Manual click required
              </span>
            )}
          </div>
          {review.picture_data_url && (
            <div className="w-fit overflow-hidden rounded bg-black/40">
              <img src={review.picture_data_url} alt="Target control preview" className="block max-h-28 w-auto" />
            </div>
          )}
          {review.wrote_preview && (
            <p className="rounded bg-[var(--color-bg-tertiary)] px-2.5 py-1.5 font-[family-name:var(--font-hud)] text-xs">
              Drafted text: "{review.wrote_preview}"
            </p>
          )}
          {review.long_text && !review.scrolled_to_bottom && (
            <div
              onScroll={(e) => {
                const el = e.currentTarget;
                if (el.scrollTop + el.clientHeight >= el.scrollHeight - 8) {
                  void api(`/review/${review.review_id}/read`, { method: 'POST' }).then(refreshState);
                }
              }}
              className="max-h-24 overflow-y-auto rounded bg-[var(--color-bg)] p-2 text-xs text-[var(--color-text-secondary)]"
            >
              {review.long_text}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!review.scrolled_to_bottom}
              onClick={() => void handleReviewRespond('allow')}
              className="rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs font-semibold text-[var(--color-on-accent)] disabled:opacity-50"
            >
              Allow (Ctrl+Shift+Enter)
            </button>
            <button type="button" onClick={() => void handleReviewRespond('deny')} className="rounded-md bg-[var(--color-bg-tertiary)] px-3 py-1.5 text-xs font-medium">
              Cancel
            </button>
            <button type="button" onClick={() => void handleReviewRespond('stop')} className="ml-auto rounded-md px-2.5 py-1.5 text-xs font-medium text-[var(--color-error)]">
              Stop Task
            </button>
          </div>
        </div>
      )}

      {tab === 'control' && (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="radiogroup" aria-label="Execution Mode">
            {(Object.keys(MODE_DESCRIPTIONS) as ExecutionMode[]).map((m) => (
              <button
                key={m}
                type="button"
                role="radio"
                aria-checked={mode === m}
                onClick={() => void updateRuntimeMode(m)}
                className={`flex flex-col items-start rounded-lg p-2.5 text-left transition-opacity focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)] ${
                  mode === m ? 'bg-[var(--color-accent-subtle)] ring-1 ring-[var(--color-accent)]' : 'bg-[var(--color-bg-secondary)] hover:opacity-90'
                }`}
              >
                <span className="text-xs font-semibold">{MODE_DESCRIPTIONS[m].label}</span>
                <span className="mt-0.5 text-[11px] leading-tight text-[var(--color-text-secondary)]">
                  {MODE_DESCRIPTIONS[m].hint}
                </span>
              </button>
            ))}
          </div>

          <form onSubmit={(e) => void handleStartTask(e)} className="flex gap-2">
            <input
              type="text"
              value={taskGoal}
              onChange={(e) => setTaskGoal(e.target.value)}
              placeholder="Run desktop task or quick command (e.g. show numbers, point to Save)..."
              className="min-w-0 flex-1 rounded-lg bg-[var(--color-input-bg)] px-3 py-2 text-xs ring-1 ring-[var(--color-border)] focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
            />
            {taskState.active ? (
              <button type="button" onClick={() => void handleStopTask()} className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-error)] px-3 py-2 text-xs font-semibold text-white">
                <Square className="h-3.5 w-3.5" aria-hidden="true" /> Stop
              </button>
            ) : (
              <button type="submit" className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-accent)] px-3 py-2 text-xs font-semibold text-[var(--color-on-accent)]">
                <Play className="h-3.5 w-3.5" aria-hidden="true" /> Run
              </button>
            )}
          </form>

          {taskState.status && (
            <div className="flex items-center justify-between rounded-lg bg-[var(--color-bg-secondary)] px-3 py-2 text-xs">
              <span className="font-[family-name:var(--font-hud)]">
                Status: {taskState.status} {taskState.turn ? `(Turn ${taskState.turn})` : ''}
              </span>
              {taskState.summary && <span className="truncate text-[var(--color-text-secondary)]">{taskState.summary}</span>}
            </div>
          )}

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <label className="flex flex-col gap-1 rounded-lg bg-[var(--color-bg-secondary)] p-2.5 text-xs">
              <span className="text-[11px] font-medium text-[var(--color-text-secondary)]">Pointer Drift</span>
              <select
                value={driftMode}
                onChange={(e) => void updateRuntimeMode(mode, e.target.value as DriftMode)}
                className="rounded bg-[var(--color-surface)] px-2 py-1 text-xs ring-1 ring-[var(--color-border)]"
              >
                <option value="sensitive">Sensitive (5px)</option>
                <option value="standard">Standard (10px)</option>
                <option value="controller">Controller / Adaptive (64px drift)</option>
              </select>
            </label>

            <label className="flex flex-col gap-1 rounded-lg bg-[var(--color-bg-secondary)] p-2.5 text-xs">
              <span className="text-[11px] font-medium text-[var(--color-text-secondary)]">Local Voice ASR</span>
              <select
                value={asrProfile}
                onChange={async (e) => {
                  const val = e.target.value;
                  await api('/asr/select', { method: 'POST', body: JSON.stringify({ model: val }) });
                  setAsrProfile(val);
                  notify(`ASR set to ${val}`);
                }}
                className="rounded bg-[var(--color-surface)] px-2 py-1 text-xs ring-1 ring-[var(--color-border)]"
              >
                {asrProfiles.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
            </label>

            <div className="flex flex-wrap items-center gap-1.5 rounded-lg bg-[var(--color-bg-secondary)] p-2.5">
              <button
                type="button"
                onClick={() => void handleToggleNumbers()}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 text-xs font-medium ring-1 ${
                  numbersOn ? 'bg-[var(--color-accent-subtle)] ring-[var(--color-accent)]' : 'bg-[var(--color-surface)] ring-[var(--color-border)]'
                }`}
              >
                <Grid2x2 className="h-3.5 w-3.5" aria-hidden="true" />
                {numbersOn ? 'Hide #s' : 'Numbers'}
              </button>
              <button
                type="button"
                onClick={() => void updateRuntimeMode(mode, driftMode, !keepLocal, privateIso)}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 text-xs font-medium ring-1 ${
                  keepLocal ? 'bg-[var(--color-accent-subtle)] ring-[var(--color-accent)]' : 'bg-[var(--color-surface)] ring-[var(--color-border)]'
                }`}
              >
                <Lock className="h-3.5 w-3.5" aria-hidden="true" /> Local-Only
              </button>
              <button
                type="button"
                onClick={() => void updateRuntimeMode(mode, driftMode, keepLocal, !privateIso)}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 text-xs font-medium ring-1 ${
                  privateIso ? 'bg-[var(--color-accent-subtle)] ring-[var(--color-accent)]' : 'bg-[var(--color-surface)] ring-[var(--color-border)]'
                }`}
              >
                <Eye className="h-3.5 w-3.5" aria-hidden="true" /> Mask Apps
              </button>
              <button
                type="button"
                onClick={async () => {
                  await api('/task/run', { method: 'POST', body: JSON.stringify({ goal: 'read_all and summarize the entire page or email', max_turns: 4 }) });
                  notify('Reading full email/page...');
                }}
                className="inline-flex items-center gap-1 rounded bg-[var(--color-surface)] px-2 py-1 text-xs font-medium ring-1 ring-[var(--color-border)]"
              >
                <BookOpen className="h-3.5 w-3.5" aria-hidden="true" /> Read Whole Page
              </button>
            </div>
          </div>
        </div>
      )}

      {tab === 'automate' && (
        <div className="flex flex-col gap-3 text-xs">
          <div className="flex flex-wrap items-center gap-2 rounded-lg bg-[var(--color-bg-secondary)] p-2.5">
            <input
              type="text"
              value={macroName}
              onChange={(e) => setMacroName(e.target.value)}
              placeholder="Macro workflow name..."
              className="min-w-0 flex-1 rounded bg-[var(--color-surface)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]"
            />
            <button
              type="button"
              onClick={() => void handleMacroToggle()}
              className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 font-semibold ${
                macroRec.recording ? 'bg-[var(--color-error)] text-white' : 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
              }`}
            >
              <CircleDot className="h-3.5 w-3.5" aria-hidden="true" />
              {macroRec.recording ? `Stop & Save (${macroRec.event_count})` : 'Record Macro'}
            </button>
            <button
              type="button"
              onClick={async () => {
                const res = await api<{ clipboard_watch: boolean }>('/automations/clipboard-watch', {
                  method: 'POST',
                  body: JSON.stringify({ enabled: !clipWatch }),
                });
                setClipWatch(res.clipboard_watch);
              }}
              className={`rounded px-2.5 py-1.5 font-medium ring-1 ${
                clipWatch ? 'bg-[var(--color-accent-subtle)] ring-[var(--color-accent)]' : 'bg-[var(--color-surface)] ring-[var(--color-border)]'
              }`}
            >
              Clipboard Watch: {clipWatch ? 'On' : 'Off'}
            </button>
          </div>

          <form onSubmit={(e) => void handleCreateRule(e)} className="grid grid-cols-1 gap-2 rounded-lg bg-[var(--color-bg-secondary)] p-2.5 sm:grid-cols-2">
            <input
              type="text"
              value={ruleName}
              onChange={(e) => setRuleName(e.target.value)}
              placeholder="Rule name (e.g. Downloads PDF)"
              className="rounded bg-[var(--color-surface)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]"
            />
            <select
              value={ruleTrigger}
              onChange={(e) => setRuleTrigger(e.target.value as AutomationRule['trigger_kind'])}
              className="rounded bg-[var(--color-surface)] px-2 py-1.5 ring-1 ring-[var(--color-border)]"
            >
              <option value="interval">Interval (seconds)</option>
              <option value="cron">Cron (min hr dom mon dow)</option>
              <option value="folder_watch">Folder Watch (dir path)</option>
              <option value="window_focus">Window Focus (app match)</option>
              <option value="clipboard_pattern">Clipboard Regex</option>
            </select>
            <input
              type="text"
              value={ruleSpecVal}
              onChange={(e) => setRuleSpecVal(e.target.value)}
              placeholder="300 | 0 9 * * 1-5 | ~/Downloads | code.exe"
              className="rounded bg-[var(--color-surface)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]"
            />
            <div className="flex gap-1.5">
              <input
                type="text"
                value={ruleGoal}
                onChange={(e) => setRuleGoal(e.target.value)}
                placeholder="Pilot goal when triggered..."
                className="min-w-0 flex-1 rounded bg-[var(--color-surface)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]"
              />
              <button type="submit" className="inline-flex items-center gap-1 rounded bg-[var(--color-accent)] px-2.5 py-1.5 font-semibold text-[var(--color-on-accent)]">
                <Timer className="h-3.5 w-3.5" aria-hidden="true" /> Add
              </button>
            </div>
          </form>

          {rules.length > 0 && (
            <div className="flex flex-col gap-1.5">
              {rules.map((r) => (
                <div key={r.rule_id} className="flex items-center justify-between rounded bg-[var(--color-bg-secondary)] px-2.5 py-2">
                  <div>
                    <span className="font-semibold">{r.name}</span>
                    <span className="ml-2 font-[family-name:var(--font-hud)] text-[11px] text-[var(--color-text-secondary)]">
                      [{r.trigger_kind}]
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={async () => {
                        await api(`/automations/${r.rule_id}/toggle`, { method: 'POST', body: JSON.stringify({ enabled: !r.enabled }) });
                        await refreshAll();
                      }}
                      className="rounded bg-[var(--color-surface)] px-2 py-1 ring-1 ring-[var(--color-border)]"
                    >
                      {r.enabled ? 'Enabled' : 'Paused'}
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete rule ${r.name}`}
                      onClick={async () => {
                        await api(`/automations/${r.rule_id}`, { method: 'DELETE' });
                        await refreshAll();
                      }}
                      className="p-1 text-[var(--color-text-secondary)] hover:text-[var(--color-error)]"
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {rollbacks.length > 0 && (
            <div>
              <h3 className="mb-1 font-semibold">File Automation Checkpoints</h3>
              <div className="flex flex-col gap-1">
                {rollbacks.slice(0, 4).map((rb) => (
                  <div key={rb.batch_id} className="flex items-center justify-between rounded bg-[var(--color-bg-secondary)] px-2.5 py-1.5">
                    <span>{rb.label} ({rb.count} files)</span>
                    <button
                      type="button"
                      disabled={rb.restored}
                      onClick={async () => {
                        await api(`/rollback/${rb.batch_id}/restore`, { method: 'POST' });
                        await refreshAll();
                        notify(`Restored ${rb.label}`);
                      }}
                      className="inline-flex items-center gap-1 rounded bg-[var(--color-surface)] px-2 py-1 ring-1 ring-[var(--color-border)] disabled:opacity-50"
                    >
                      <RotateCcw className="h-3 w-3" aria-hidden="true" /> {rb.restored ? 'Restored' : 'Undo'}
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {tab === 'workflows' && (
        <div className="flex flex-col gap-3 text-xs">
          <form onSubmit={(e) => void handleSemanticSearch(e)} className="flex gap-2">
            <input
              type="text"
              value={semQuery}
              onChange={(e) => setSemQuery(e.target.value)}
              placeholder="Semantic search across workflows, routines & app notes (embeddinggemma)..."
              className="min-w-0 flex-1 rounded bg-[var(--color-input-bg)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]"
            />
            <button type="submit" className="inline-flex items-center gap-1 rounded bg-[var(--color-bg-tertiary)] px-2.5 py-1.5 font-medium">
              <Search className="h-3.5 w-3.5" aria-hidden="true" /> Find
            </button>
          </form>

          {semHits.length > 0 && (
            <div className="flex flex-col gap-1 rounded bg-[var(--color-bg-secondary)] p-2">
              {semHits.map((h) => (
                <div key={h.item_id} className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">[{h.kind}] {h.title}</span>
                  <span className="font-[family-name:var(--font-hud)] text-[10px] text-[var(--color-text-secondary)]">
                    {h.score} ({h.method})
                  </span>
                </div>
              ))}
            </div>
          )}

          <div>
            <h3 className="mb-1.5 flex items-center gap-1.5 font-semibold">
              <FileCode2 className="h-3.5 w-3.5 text-[var(--color-accent)]" aria-hidden="true" />
              Per-App Preferences (Injected only inside matching window)
            </h3>
            <form onSubmit={(e) => void handleAddNote(e)} className="flex gap-2">
              <input type="text" value={noteApp} onChange={(e) => setNoteApp(e.target.value)} placeholder="App (e.g. Outlook)" className="w-32 rounded bg-[var(--color-input-bg)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]" />
              <input type="text" value={noteBody} onChange={(e) => setNoteBody(e.target.value)} placeholder="Rule (e.g. Sign emails cleanly)" className="min-w-0 flex-1 rounded bg-[var(--color-input-bg)] px-2.5 py-1.5 ring-1 ring-[var(--color-border)]" />
              <button type="submit" className="rounded bg-[var(--color-accent)] px-3 py-1.5 font-medium text-[var(--color-on-accent)]">Add</button>
            </form>
            <div className="mt-2 flex flex-col gap-1.5">
              {Object.entries(appNotes).map(([appKey, lines]) => (
                <div key={appKey} className="flex items-start justify-between rounded bg-[var(--color-bg-secondary)] px-2.5 py-2">
                  <div>
                    <span className="font-[family-name:var(--font-hud)] font-semibold">{appKey}</span>
                    <ul className="mt-0.5 list-disc pl-4 text-[var(--color-text-secondary)]">
                      {lines.map((ln, idx) => <li key={idx}>{ln}</li>)}
                    </ul>
                  </div>
                  <button
                    type="button"
                    aria-label={`Remove notes for ${appKey}`}
                    onClick={async () => {
                      await api(`/app-notes/${encodeURIComponent(appKey)}`, { method: 'DELETE' });
                      await refreshAll();
                    }}
                    className="p-1 text-[var(--color-text-secondary)] hover:text-[var(--color-error)]"
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                </div>
              ))}
            </div>
          </div>

          <div>
            <h3 className="mb-1.5 font-semibold">Saved Workflows ({workflows.length})</h3>
            <div className="flex flex-col gap-1.5">
              {workflows.map((wf) => (
                <div key={wf.name} className="flex items-center justify-between rounded bg-[var(--color-bg-secondary)] px-2.5 py-2">
                  <div>
                    <span className="font-semibold">{wf.name}</span>
                    <span className="ml-2 text-[var(--color-text-secondary)]">{wf.steps.length} steps</span>
                  </div>
                  <button
                    type="button"
                    onClick={() => void api('/workflows/run', { method: 'POST', body: JSON.stringify({ name: wf.name }) })}
                    className="rounded bg-[var(--color-accent)] px-2.5 py-1 font-medium text-[var(--color-on-accent)]"
                  >
                    Run
                  </button>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {tab === 'keys' && (
        <div className="flex flex-col gap-2.5 text-xs">
          <p className="text-[var(--color-text-secondary)]">
            Active now: NVIDIA NIM free VLM/Decision + local Ollama gemma4:e4b &amp; embeddinggemma. Optional extra free slots below stay saved locally in cloud-keys.env.
          </p>
          {keySlots.map((s) => (
            <div key={s.env} className="flex flex-col gap-1.5 rounded-lg bg-[var(--color-bg-secondary)] p-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 font-semibold">
                  <KeyRound className="h-3.5 w-3.5 text-[var(--color-accent)]" aria-hidden="true" />
                  {s.label}
                </span>
                <span className={`rounded px-1.5 py-0.5 font-[family-name:var(--font-hud)] text-[10px] ${
                  s.present ? 'bg-[var(--color-accent-subtle)] text-[var(--color-accent)]' : 'bg-[var(--color-surface)] text-[var(--color-text-secondary)]'
                }`}>
                  {s.present ? 'Ready' : 'Optional slot empty'}
                </span>
              </div>
              <div className="flex gap-2">
                <input
                  type="password"
                  value={keyDrafts[s.env] || ''}
                  onChange={(e) => setKeyDrafts((d) => ({ ...d, [s.env]: e.target.value }))}
                  placeholder={s.present ? '•••••••• (Saved — paste to update)' : `Paste ${s.env} here...`}
                  className="min-w-0 flex-1 rounded bg-[var(--color-surface)] px-2.5 py-1 ring-1 ring-[var(--color-border)]"
                />
                <button
                  type="button"
                  onClick={async () => {
                    const val = (keyDrafts[s.env] || '').trim();
                    if (!val) return;
                    await api('/keys', { method: 'POST', body: JSON.stringify({ env: s.env, value: val }) });
                    setKeyDrafts((d) => ({ ...d, [s.env]: '' }));
                    await refreshAll();
                    notify(`Saved ${s.env}`);
                  }}
                  className="rounded bg-[var(--color-accent)] px-2.5 py-1 font-medium text-[var(--color-on-accent)]"
                >
                  Save
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {tab === 'clocks' && (
        <div className="flex flex-col gap-3 text-xs">
          {doctor?.gpu?.available && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[var(--color-bg-secondary)] px-3 py-2 font-[family-name:var(--font-hud)]">
              <span className="inline-flex items-center gap-1.5">
                <Cpu className="h-3.5 w-3.5 text-[var(--color-accent)]" aria-hidden="true" />
                {doctor.gpu.name}
              </span>
              <span>
                VRAM Free: {doctor.gpu.vram_free_mb} / {doctor.gpu.vram_total_mb} MB | Ollama: {doctor.ollama?.models.join(', ') || 'idle'} | NIM Key: {doctor.nvidia_api_key_present ? 'Ready' : 'Missing'}
              </span>
            </div>
          )}

          <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            {CLOCK_LABELS.map(({ key, label }) => {
              const m = clocks[key];
              return (
                <div key={key} className="flex items-center justify-between rounded bg-[var(--color-bg-secondary)] px-3 py-2 font-[family-name:var(--font-hud)]">
                  <span className="inline-flex items-center gap-1.5 text-[var(--color-text-secondary)]">
                    <Activity className="h-3 w-3 text-[var(--color-accent)]" aria-hidden="true" />
                    {label}
                  </span>
                  <span>{m ? `p50 ${m.p50}ms / p95 ${m.p95}ms` : '—'}</span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
};

export default UltronUpgradePanel;
