const NODE_LABELS = {
  get_fdr_context: 'Load FDR and verification context',
  retrieve_document: 'Retrieve and integrity-check document',
  extract_document: 'Extract document fields',
  validate_fields: 'Validate declarations and extracted fields',
  detect_discrepancies: 'Detect declaration and evidence discrepancies',
  verify_bank: 'Verifying with bank',
  evaluate_policy: 'Evaluate verification policy',
  persist_result: 'Persist verification evidence',
  route_case: 'Route case for review',
};

const SHORT_NODE_LABELS = {
  get_fdr_context: 'Loading FDR context',
  retrieve_document: 'Retrieving document',
  extract_document: 'Extracting document fields',
  validate_fields: 'Validating fields',
  detect_discrepancies: 'Detecting discrepancies',
  verify_bank: 'Verifying with bank',
  evaluate_policy: 'Evaluating policy',
  persist_result: 'Saving results',
  route_case: 'Routing case',
};

const STATUS_CHIPS = {
  running: 'Running…',
  waiting_human: 'Waiting for official review',
  completed: 'Completed',
  failed: 'Verification failed',
  waiting_correction: 'Waiting for institution',
};

function etaText(progress) {
  if (progress.status === 'running') {
    if (!progress.completed_steps) return 'Calculating…';
    const seconds = Math.max(1, Math.round((progress.estimated_remaining_ms || 0) / 1000));
    return `~${seconds} second${seconds === 1 ? '' : 's'} remaining`;
  }
  return null;
}

function messageText(progress, workerBusy) {
  if (progress.status === 'waiting_human') return 'Verification complete — waiting for AICTE Official review';
  if (progress.status === 'completed') return 'Verification complete';
  if (progress.status === 'failed') return 'Verification failed — tap Retry';
  if (progress.status === 'waiting_correction') return 'Waiting for corrected scan from institution';
  if (progress.status === 'running' && progress.execution_state === 'running' && !workerBusy) {
    return 'Resuming verification — use Resume verification to continue';
  }
  if (progress.status === 'running' && progress.current_node) {
    return SHORT_NODE_LABELS[progress.current_node] || NODE_LABELS[progress.current_node] || 'Verification in progress';
  }
  return progress.message || 'Verification queued';
}

export default function VerificationProgress({ progress, workerBusy = false }) {
  if (!progress || !progress.total_steps) return null;
  const percent = Math.max(0, Math.min(100, progress.percent || 0));
  const label = NODE_LABELS[progress.current_node] || SHORT_NODE_LABELS[progress.current_node] || progress.current_node;
  const chip = STATUS_CHIPS[progress.status] || 'Running…';
  const eta = etaText(progress);
  const running = progress.status === 'running';
  return (
    <div
      className="mb-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm"
      role="status"
      aria-live="polite"
      aria-label="Verification progress"
      data-testid="verification-progress"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold text-slate-900">
          {progress.current_node
            ? `Step ${progress.current_step} of ${progress.total_steps} — ${label}`
            : progress.status === 'completed' || progress.status === 'waiting_human'
              ? `Step ${progress.total_steps} of ${progress.total_steps} — Verification complete`
              : 'Verification queued'}
        </p>
        <span
          className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
            progress.status === 'failed'
              ? 'bg-red-100 text-red-800'
              : progress.status === 'running'
                ? 'bg-indigo-100 text-indigo-900'
                : 'bg-emerald-100 text-emerald-900'
          }`}
        >
          {chip}
        </span>
      </div>
      <div
        className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-200"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-label="Verification progress percent"
      >
        <div
          className={`h-full rounded-full transition-all duration-500 ${
            progress.status === 'failed' ? 'bg-red-600' : running ? 'bg-indigo-700' : 'bg-emerald-600'
          }`}
          style={{ width: `${percent}%` }}
        />
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
        <span>{messageText(progress, workerBusy)}</span>
        <span>
          {percent}%{eta ? ` · ${eta}` : ''}
        </span>
      </div>
    </div>
  );
}
