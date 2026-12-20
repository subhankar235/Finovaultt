import { useState, useEffect } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { client } from '../../api/client';
import {
  getOperation,
  getOperationStatus,
  runOperation,
  requestOperationApproval,
  decideOperationApproval,
  getOperationReport,
} from '../../api/operations.api';
import {
  EmptyState,
  ErrorState,
  LoadingState,
  useToast,
} from '../../components/common/PageStates';
import {
  Activity,
  AlertCircle,
  ArrowRight,
  Bell,
  Check,
  Clock,
  Command,
  Globe,
  Play,
  ShieldAlert,
  TrendingUp,
  User,
  X,
  Zap,
  Menu,
  Copy,
} from 'lucide-react';

const STATUS_COLORS = {
  created: 'bg-slate-100 text-slate-700',
  investigating: 'bg-blue-100 text-blue-700',
  diagnosing: 'bg-blue-100 text-blue-700',
  planning: 'bg-amber-100 text-amber-700',
  awaiting_approval: 'bg-amber-100 text-amber-700',
  approved: 'bg-green-100 text-green-700',
  executing: 'bg-blue-100 text-blue-700',
  verifying: 'bg-blue-100 text-blue-700',
  resolved: 'bg-emerald-100 text-emerald-700',
  partially_resolved: 'bg-amber-100 text-amber-700',
  failed: 'bg-red-100 text-red-700',
  escalated: 'bg-red-100 text-red-700',
  cancelled: 'bg-slate-100 text-slate-700',
};

const STEP_STATUS_COLORS = {
  pending: 'bg-slate-100 text-slate-700',
  running: 'bg-blue-100 text-blue-700',
  succeeded: 'bg-emerald-100 text-emerald-700',
  failed: 'bg-red-100 text-red-700',
  skipped: 'bg-slate-100 text-slate-500',
  blocked: 'bg-amber-100 text-amber-700',
};

export default function OperationDetail() {
  const { operationId } = useParams();
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();

  const op = useQuery({
    queryKey: ['operation-detail', operationId],
    queryFn: () => getOperation(operationId).then((r) => r.data),
    refetchInterval: 5000,
  });

  const status = useQuery({
    queryKey: ['operation-status', operationId],
    queryFn: () => getOperationStatus(operationId).then((r) => r.data),
    refetchInterval: 5000,
  });

  const runOp = useMutation({
    mutationFn: () => runOperation(operationId),
    onSuccess: () => {
      toast('Operation executed');
      qc.invalidateQueries({ queryKey: ['operation-detail', operationId] });
      qc.invalidateQueries({ queryKey: ['operation-status', operationId] });
      qc.invalidateQueries({ queryKey: ['operations'] });
    },
    onError: (err) => toast(`Execution failed: ${err.message}`),
  });

  const requestApproval = useMutation({
    mutationFn: (body) => requestOperationApproval(operationId, body),
    onSuccess: (data) => {
      toast('Approval requested');
      qc.invalidateQueries({ queryKey: ['operation-detail', operationId] });
    },
    onError: (err) => toast(`Approval request failed: ${err.message}`),
  });

  const decideApproval = useMutation({
    mutationFn: (body) => decideOperationApproval(operationId, body),
    onSuccess: (data) => {
      toast(`Approval ${data.decision}`);
      qc.invalidateQueries({ queryKey: ['operation-detail', operationId] });
      qc.invalidateQueries({ queryKey: ['operation-status', operationId] });
    },
    onError: (err) => toast(`Approval decision failed: ${err.message}`),
  });

  const generateReport = useMutation({
    mutationFn: () => getOperationReport(operationId, { include_evidence: true }),
    onSuccess: (data) => {
      toast('Report generated');
      console.log('Report:', data);
    },
    onError: (err) => toast(`Report failed: ${err.message}`),
  });

  if (op.isLoading) return <LoadingState label="Loading operation"/>;
  if (op.isError) return <ErrorState error={op.error} onRetry={()=>op.refetch()}/>;

  const data = op.data;
  const isTerminal = ['resolved', 'partially_resolved', 'failed', 'escalated', 'cancelled'].includes(data.status);

  return (
    <section className="min-h-screen bg-[#edf2f8] text-[#273544]">
      <header className="border-b bg-white/95 px-6 py-4 backdrop-blur">
        <div className="flex items-center justify-between gap-4">
          <div>
            <Link to="/admin/operations" className="text-sm text-indigo-600 hover:underline">
              ← Back to Operations
            </Link>
            <h1 className="text-3xl font-bold mt-1">Operation {data.operation_id}</h1>
            <p className="text-slate-600">
              {data.diagnosis_summary || 'Operation investigation and recovery'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <span className={`px-3 py-1 rounded-full text-xs font-semibold ${STATUS_COLORS[data.status] || STATUS_COLORS.created}`}>
              {data.status.replace('_', ' ')}
            </span>
            {data.approval_required && data.approval_decision === 'pending' && (
              <span className="px-3 py-1 rounded-full bg-amber-100 text-amber-700 text-xs font-semibold">
                Awaiting Approval
              </span>
            )}
          </div>
        </div>
      </header>

      <div className="p-6 sm:p-8">
        {/* Status Cards */}
        <div className="grid gap-4 sm:grid-cols-4 mb-6">
          {[{
            label: 'Status',
            value: data.status.replace('_', ' '),
            color: STATUS_COLORS[data.status] || STATUS_COLORS.created,
          }, {
            label: 'Risk Level',
            value: data.risk_level,
            color: data.risk_level === 'high' ? 'bg-red-100 text-red-700' : data.risk_level === 'medium' ? 'bg-amber-100 text-amber-700' : 'bg-green-100 text-green-700',
          }, {
            label: 'Executions',
            value: data.execution_count,
            color: 'bg-blue-100 text-blue-700',
          }, {
            label: 'Retries',
            value: data.retry_count,
            color: 'bg-amber-100 text-amber-700',
          }].map((card, i) => (
            <article key={i} className="rounded-xl border bg-white p-4">
              <p className="text-xs uppercase text-slate-500">{card.label}</p>
              <p className={`mt-2 text-2xl font-bold ${card.color}`}>{card.value}</p>
            </article>
          ))}
        </div>

        {/* Action Bar */}
        <div className="flex flex-wrap gap-3 mb-6">
          {!isTerminal && (
            <button
              onClick={() => runOp.mutate()}
              disabled={runOp.isPending}
              className="rounded-lg bg-indigo-950 px-4 py-2 text-white font-semibold disabled:opacity-50 flex items-center gap-2"
            >
              {runOp.isPending ? 'Running…' : <><Play size={14}/> Run Operation</>}
            </button>
          )}
          {data.approval_required && data.approval_decision === 'pending' && (
            <button
              onClick={() => {
                const planHash = window.prompt('Enter plan hash:');
                if (!planHash) return;
                const toolName = window.prompt('Enter tool name:');
                if (!toolName) return;
                const rationale = window.prompt('Enter approval rationale:');
                if (!rationale) return;
                requestApproval.mutate({
                  operation_id: operationId,
                  plan_hash: planHash,
                  tool_name: toolName,
                  tool_args: {},
                  rationale,
                });
              }}
              className="rounded-lg bg-amber-950 px-4 py-2 text-white font-semibold"
            >
              Request Approval
            </button>
          )}
          <button
            onClick={() => generateReport.mutate()}
            disabled={generateReport.isPending}
            className="rounded-lg border bg-white px-4 py-2 text-slate-700 font-semibold disabled:opacity-50"
          >
            Generate Report
          </button>
          <button
            onClick={() => window.print()}
            className="rounded-lg border bg-white px-4 py-2 text-slate-700 font-semibold"
          >
            Print
          </button>
        </div>

        {/* Root Cause & Diagnosis */}
        {data.root_cause && (
          <article className="rounded-xl border bg-white p-6 mb-6">
            <h2 className="text-lg font-bold mb-2">Root Cause & Diagnosis</h2>
            <div className="bg-amber-50 border border-amber-200 rounded-lg p-4">
              <p className="text-sm text-slate-700">{data.diagnosis_summary || 'No diagnosis available.'}</p>
              {data.root_cause && (
                <p className="mt-2 text-xs font-semibold text-amber-700">Root cause: {data.root_cause}</p>
              )}
            </div>
          </article>
        )}

        {/* Steps */}
        {data.steps?.length && (
          <article className="rounded-xl border bg-white p-6 mb-6">
            <h2 className="text-lg font-bold mb-4">Execution Steps</h2>
            <div className="space-y-3">
              {data.steps.map((step, i) => (
                <div key={i} className="rounded-lg border p-4 flex items-start gap-3">
                  <div className="flex-shrink-0 mt-1">
                    <span className={`w-6 h-6 rounded-full flex items-center justify-center text-xs font-bold ${STEP_STATUS_COLORS[step.status] || STEP_STATUS_COLORS.pending}`}>
                      {i + 1}
                    </span>
                  </div>
                  <div className="flex-1">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-sm">{step.step_name}</span>
                      <span className={`px-2 py-0.5 rounded text-xs font-semibold ${STEP_STATUS_COLORS[step.status] || STEP_STATUS_COLORS.pending}`}>
                        {step.status}
                      </span>
                      {step.agent_name && (
                        <span className="text-xs text-slate-500">{step.agent_name}</span>
                      )}
                    </div>
                    {step.tool_name && (
                      <p className="text-xs text-slate-600 mt-1">Tool: {step.tool_name}</p>
                    )}
                    {step.error && (
                      <p className="text-xs text-red-700 mt-1">Error: {step.error}</p>
                    )}
                    {step.result && (
                      <details className="mt-2">
                        <summary className="text-xs text-blue-600 cursor-pointer">View result</summary>
                        <pre className="mt-2 text-xs bg-slate-50 p-2 rounded overflow-x-auto">{JSON.stringify(step.result, null, 2)}</pre>
                      </details>
                    )}
                  </div>
                  <div className="text-right text-xs text-slate-500">
                    {step.started_at && <div>{new Date(step.started_at).toLocaleTimeString()}</div>}
                    {step.completed_at && <div>{new Date(step.completed_at).toLocaleTimeString()}</div>}
                    {step.duration_ms && <div>{step.duration_ms}ms</div>}
                  </div>
                </div>
              ))}
            </div>
          </article>
        )}

        {/* Approval Section */}
        {data.approval && (
          <article className="rounded-xl border bg-white p-6 mb-6">
            <h2 className="text-lg font-bold mb-4">Approval</h2>
            <div className="bg-amber-50 border border-amber-200 rounded-lg p-4">
              <p className="text-sm text-slate-700">
                Decision: <span className="font-semibold">{data.approval.decision}</span>
              </p>
              {data.approval.rationale && (
                <p className="text-sm text-slate-600 mt-1">Rationale: {data.approval.rationale}</p>
              )}
              {data.approval.decided_at && (
                <p className="text-xs text-slate-500 mt-1">Decided at: {new Date(data.approval.decided_at).toLocaleString()}</p>
              )}
            </div>
            {data.approval.decision === 'pending' && (
              <div className="mt-4 flex gap-3">
                <button
                  onClick={() => {
                    if (window.confirm('Approve this operation?')) {
                      decideApproval.mutate({ decision: 'approve', rationale: 'Approved via Operation Agent dashboard' });
                    }
                  }}
                  className="rounded-lg bg-green-600 px-4 py-2 text-white font-semibold"
                >
                  Approve
                </button>
                <button
                  onClick={() => {
                    if (window.confirm('Reject this operation?')) {
                      decideApproval.mutate({ decision: 'reject', rationale: 'Rejected via Operation Agent dashboard' });
                    }
                  }}
                  className="rounded-lg bg-red-600 px-4 py-2 text-white font-semibold"
                >
                  Reject
                </button>
              </div>
            )}
          </article>
        )}

        {/* Audit Trail */}
        {data.audit_trail?.length && (
          <article className="rounded-xl border bg-white p-6">
            <h2 className="text-lg font-bold mb-4">Audit Trail</h2>
            <div className="overflow-x-auto rounded-lg border bg-white">
              <table className="w-full text-left text-sm">
                <thead className="bg-slate-50">
                  <tr>
                    <th className="p-3">Time</th>
                    <th className="p-3">Action</th>
                    <th className="p-3">From</th>
                    <th className="p-3">To</th>
                    <th className="p-3">Actor</th>
                  </tr>
                </thead>
                <tbody>
                  {data.audit_trail.map((entry, i) => (
                    <tr key={i} className="border-t">
                      <td className="p-3 text-xs text-slate-600">
                        {entry.created_at ? new Date(entry.created_at).toLocaleString() : '—'}
                      </td>
                      <td className="p-3 text-xs font-semibold">{entry.action}</td>
                      <td className="p-3 text-xs text-slate-500">{entry.from_status || '—'}</td>
                      <td className="p-3 text-xs">{entry.to_status}</td>
                      <td className="p-3 text-xs text-slate-500">{entry.actor_type || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </article>
        )}

        {(!data.steps?.length && !data.audit_trail?.length) && (
          <EmptyState title="No execution data">
            Run the operation to see investigation, planning, and execution results.
          </EmptyState>
        )}
      </div>
    </section>
  );
}
