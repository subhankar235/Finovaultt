import { Link, useParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { client } from '../../api/client';
import { ErrorState, LoadingState } from '../../components/common/PageStates';

const taskLabels = {
  list_recent_fdrs: 'Retrieve recent FDR records',
  count_fdrs: 'Count authorized FDR records',
  find_fdrs: 'Find FDRs matching the maturity criteria',
  list_cases: 'Review matching workflow cases',
  get_fdr_details: 'Review FDR details and recorded evidence',
  analyze_maturing_discrepancies: 'Analyze maturity and discrepancy records',
  list_unresolved_discrepancies: 'Review unresolved discrepancies',
  recheck_document: 'Reprocess the selected FDR documents',
  prepare_reminders: 'Prepare reminder drafts',
  escalate_cases: 'Escalate matching cases',
  explain_case_status: 'Review workflow status',
  get_task_status: 'Retrieve the saved command status',
};
const taskLabel = (tool) => taskLabels[tool] || 'Complete the requested FDR operation';

function StructuredToolResult({ step }) {
  const data = step?.result?.data;
  if (!data || typeof data !== 'object') return null;
  const groups = Array.isArray(data.grouped_by_institution) ? data.grouped_by_institution : null;
  const records = groups
    ? groups.flatMap((group) => (group.records || []).map((record) => ({ ...record, _institution: group.institution })))
    : (data.records || data.results || data.discrepancies || data.unresolved_discrepancies || []);
  if (!Array.isArray(records) || records.length === 0) return null;
  const visible = records.slice(0, 500);
  const total = data.total_count ?? data.total ?? data.found ?? records.length;
  return (
    <div className="mt-3 rounded-lg border bg-white p-3">
      <p className="text-sm font-semibold">
        Tool records · showing {visible.length} of {total}{data.truncated ? ' (capped)' : ''}
      </p>
      {groups ? groups.map((group) => (
        <section key={group.institution} className="mt-2">
          <h5 className="text-sm font-medium">{group.institution} · {group.count}</h5>
        </section>
      )) : null}
      <ul className="mt-2 max-h-[32rem] space-y-1 overflow-auto text-xs">
        {visible.map((record, index) => (
          <li key={`${record.fdr_id || record.fdr_number || record.id || 'row'}-${index}`} className="rounded bg-slate-50 p-2">
            <strong>{record.fdr_number || `FDR #${record.fdr_id || record.id || '—'}`}</strong>
            {record._institution ? ` · ${record._institution}` : ''}
            {record.field ? ` · ${record.field} discrepancy (${record.severity || 'severity not recorded'})` : ''}
            {record.bank_name ? ` · ${record.bank_name}` : ''}
            {record.amount != null ? ` · amount ${Number(record.amount).toLocaleString()}` : ''}
            {record.maturity_date ? ` · maturity ${record.maturity_date}` : ''}
            {record.record_status || record.lifecycle_state ? ` · ${record.lifecycle_state || record.record_status}` : ''}
            {record.observed_value != null ? ` · observed ${record.observed_value}` : ''}
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function CommandResult() {
  const { id } = useParams();
  const query = useQuery({
    queryKey: ['command-detail', id],
    queryFn: () => client.get(`/commands/${id}`).then((r) => r.data),
  });

  if (query.isLoading) return <LoadingState label="Loading command result" />;
  if (query.isError) {
    return <ErrorState error={query.error} onRetry={() => query.refetch()} label="Could not load command result" />;
  }

  const command = query.data;
  const steps = command.steps || [];
  const answerSteps = steps.filter((step) => step.result?.answer || step.result?.data);

  return (
    <section>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-sm font-semibold uppercase tracking-wide text-indigo-700">Command Result</p>
          <h1 className="mb-2 mt-1 text-3xl font-bold">Command #{command.id}</h1>
        </div>
        <Link
          to="../.."
          relative="path"
          className="rounded-lg border border-indigo-200 px-3 py-2 text-sm font-medium text-indigo-800 hover:bg-indigo-50"
        >
          Back to Command Center
        </Link>
      </div>

      <article className="rounded-xl border bg-white p-5">
        <p className="text-sm text-slate-600">
          <span className="font-semibold text-slate-900">Status:</span>{' '}
          <span className="uppercase">{command.status}</span>
        </p>
        <p className="mt-2 text-sm text-slate-700">
          <span className="font-semibold text-slate-900">Request:</span> {command.raw_command}
        </p>
        {command.created_at && (
          <p className="mt-1 text-xs text-slate-500">Created: {new Date(command.created_at).toLocaleString()}</p>
        )}
        {command.execution?.stage && (
          <p className="mt-1 text-xs text-slate-500">
            Stage: {command.execution.stage}
            {command.execution.queue_wait_ms != null ? ` · queue wait ${(command.execution.queue_wait_ms / 1000).toFixed(1)}s` : ''}
            {command.execution.execution_duration_ms != null ? ` · execution ${(command.execution.execution_duration_ms / 1000).toFixed(1)}s` : ''}
          </p>
        )}
        {command.workflow_references?.length > 0 && (
          <section className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-4">
            <h2 className="text-sm font-semibold">Linked background workflows</h2>
            <ul className="mt-2 space-y-2 text-sm">
              {command.workflow_references.map((reference) => (
                <li key={`${reference.workflow_id}-${reference.task_id}`}>
                  <Link
                    to={`/official/workflows/${reference.workflow_id}`}
                    className="font-medium text-indigo-700 underline"
                  >
                    FDR workflow #{reference.workflow_id}
                  </Link>
                  {' · '}{reference.status}
                  {reference.result_reference?.verification_run_id
                    ? ` · verification run #${reference.result_reference.verification_run_id}` : ''}
                </li>
              ))}
            </ul>
          </section>
        )}

        {command.result_summary && (
          <div className="prose prose-sm mt-4 max-w-none rounded bg-slate-50 p-4">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{command.result_summary}</ReactMarkdown>
          </div>
        )}

        {answerSteps.length > 0 && (
          <div className="mt-4 space-y-4">
            {answerSteps.map((step) => (
              <section key={step.task_id || step.step || step.tool} className="rounded-lg border p-4">
                <h2 className="text-sm font-semibold text-slate-800">
                  {step.step ? `Step ${step.step}: ` : ''}{taskLabel(step.tool)}
                </h2>
                {step.result?.answer && (
                  <div className="prose prose-sm mt-2 max-w-none text-slate-900">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{step.result.answer}</ReactMarkdown>
                  </div>
                )}
                <StructuredToolResult step={step} />
                {step.workflow_results?.length > 0 && (
                  <pre className="mt-3 max-h-80 overflow-auto rounded bg-slate-50 p-3 text-xs">
                    {JSON.stringify(step.workflow_results, null, 2)}
                  </pre>
                )}
              </section>
            ))}
          </div>
        )}

        {steps.length > 0 && (
          <details className="mt-4">
            <summary className="cursor-pointer text-sm font-medium text-slate-700">Execution details</summary>
            <ol className="mt-2 space-y-2 text-sm">
              {steps.map((step, index) => (
                <li key={step.task_id || index} className="rounded border p-3">
                  <div className="flex justify-between gap-3">
                    <span className="font-medium">{taskLabel(step.tool)}</span>
                    <span className="text-xs uppercase text-slate-500">{step.status}</span>
                  </div>
                  {step.error && <p className="mt-2 text-xs text-red-700">{step.error}</p>}
                </li>
              ))}
            </ol>
          </details>
        )}
      </article>
    </section>
  );
}
