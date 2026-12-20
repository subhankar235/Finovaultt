import { useState, useEffect, useCallback } from 'react';
import { useQuery, useQueryClient, useMutation } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { client } from '../../api/client';
import {
  createOperation,
  runOperation,
  getOperation,
  getOperationStatus,
  listOperations,
  requestOperationApproval,
  decideOperationApproval,
  getOperationToolCatalog,
  getOperationReport,
} from '../../api/operations.api';
import {
  EmptyState,
  ErrorState,
  LoadingState,
  LiveStatus,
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

const RISK_COLORS = {
  read_only: 'bg-green-100 text-green-700',
  low: 'bg-green-100 text-green-700',
  medium: 'bg-amber-100 text-amber-700',
  high: 'bg-red-100 text-red-700',
};

export default function OperationAgentDashboard() {
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const [newIncident, setNewIncident] = useState('');
  const [newSeverity, setNewSeverity] = useState('medium');
  const [selectedOp, setSelectedOp] = useState(null);

  const ops = useQuery({
    queryKey: ['operations'],
    queryFn: () => listOperations({ limit: 50 }).then((r) => r.data),
    refetchInterval: 15000,
  });

  const catalog = useQuery({
    queryKey: ['operation-tools'],
    queryFn: () => getOperationToolCatalog().then((r) => r.data),
    enabled: false, // Load on demand
  });

  const createOp = useMutation({
    mutationFn: (body) => createOperation(body),
    onSuccess: (data) => {
      toast('Operation created');
      setNewIncident('');
      qc.invalidateQueries({ queryKey: ['operations'] });
      navigate(`/admin/operations/${data.operation_id}`);
    },
    onError: (err) => toast(`Creation failed: ${err.message}`),
  });

  const runOp = useMutation({
    mutationFn: (id) => runOperation(id),
    onSuccess: (data) => {
      toast('Operation executed');
      qc.invalidateQueries({ queryKey: ['operations'] });
      if (selectedOp) setSelectedOp(data);
    },
    onError: (err) => toast(`Execution failed: ${err.message}`),
  });

  const handleCreate = (e) => {
    e.preventDefault();
    if (!newIncident.trim()) return;
    createOp.mutate({
      incident_description: newIncident,
      incident_severity: newSeverity,
    });
  };

  if (ops.isLoading) return <LoadingState label="Loading operations"/>;
  if (ops.isError) return <ErrorState error={ops.error} onRetry={()=>ops.refetch()}/>;

  return (
    <section className="min-h-screen bg-[#edf2f8] text-[#273544]">
      <header className="border-b bg-white/95 px-6 py-4 backdrop-blur">
        <div className="flex items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold">Operation Agent</h1>
            <p className="text-slate-600">
              Investigate incidents, execute recovery actions, and verify results.
            </p>
          </div>
          <Link to="/admin" className="rounded-lg border bg-white px-4 py-2 text-sm font-semibold hover:bg-[#F1F5FA]">
            Back to Admin
          </Link>
        </div>
      </header>

      <div className="p-6 sm:p-8">
        {/* Create Operation Card */}
        <article className="rounded-xl border bg-white p-6 mb-6">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-xl font-bold">New Operation</h2>
            <span className="inline-flex items-center gap-1 px-2 py-1 rounded bg-blue-50 text-blue-700 text-xs font-semibold">
              <Zap size={12}/> LangGraph-powered
            </span>
          </div>
          <p className="text-sm text-slate-600 mb-4">
            Describe the incident or issue. The Operation Agent will investigate,
            plan recovery, and execute authorized actions.
          </p>
          <form onSubmit={handleCreate} className="grid gap-3 sm:grid-cols-3 items-end">
            <div className="col-span-2 sm:col-span-2">
              <label className="block text-xs font-semibold mb-1">Incident description</label>
              <input
                value={newIncident}
                onChange={(e) => setNewIncident(e.target.value)}
                placeholder="e.g. Dead letters in outbox, stuck workflow cases, notification failures"
                className="w-full rounded border p-2 text-sm"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold mb-1">Severity</label>
              <select
                value={newSeverity}
                onChange={(e) => setNewSeverity(e.target.value)}
                className="w-full rounded border p-2 text-sm"
              >
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
                <option value="critical">Critical</option>
              </select>
            </div>
            <button
              disabled={createOp.isPending || !newIncident.trim()}
              className="rounded-lg bg-indigo-950 px-4 py-2 text-white font-semibold disabled:opacity-50"
            >
              {createOp.isPending ? 'Creating…' : 'Create Operation'}
            </button>
          </form>
        </article>

        {/* Operations List */}
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-xl font-bold">Operations</h2>
          <LiveStatus active={true}/>
        </div>

        {!ops.data?.length ? (
          <EmptyState title="No operations yet">
            Create your first operation to investigate and recover from incidents.
          </EmptyState>
        ) : (
          <div className="overflow-x-auto rounded-xl border bg-white">
            <table className="w-full text-left text-sm">
              <thead className="bg-slate-50">
                <tr>
                  <th className="p-3">Operation ID</th>
                  <th className="p-3">Status</th>
                  <th className="p-3">Risk</th>
                  <th className="p-3">Incident</th>
                  <th className="p-3">Initiator</th>
                  <th className="p-3">Created</th>
                  <th className="p-3">Actions</th>
                </tr>
              </thead>
              <tbody>
                {ops.data.map((op) => (
                  <tr key={op.operation_id} className="border-t hover:bg-slate-50/50">
                    <td className="p-3 font-mono text-xs">{op.operation_id}</td>
                    <td className="p-3">
                      <span className={`px-2 py-0.5 rounded text-xs font-semibold ${STATUS_COLORS[op.status] || STATUS_COLORS.created}`}>
                        {op.status.replace('_', ' ')}
                      </span>
                    </td>
                    <td className="p-3">
                      <span className={`px-2 py-0.5 rounded text-xs font-semibold ${RISK_COLORS[op.risk_level] || RISK_COLORS.low}`}>
                        {op.risk_level}
                      </span>
                    </td>
                    <td className="p-3 truncate max-w-xs">{op.incident_id || '—'}</td>
                    <td className="p-3">{op.initiator_type}</td>
                    <td className="p-3 text-slate-600 text-xs">
                      {op.created_at ? new Date(op.created_at).toLocaleString() : '—'}
                    </td>
                    <td className="p-3">
                      <button
                        onClick={() => {
                          setSelectedOp(op);
                          navigate(`/admin/operations/${op.operation_id}`);
                        }}
                        className="text-xs text-indigo-600 hover:underline"
                      >
                        View details
                      </button>
                      {op.status === 'created' && (
                        <button
                          onClick={() => runOp.mutate(op.operation_id)}
                          className="ml-2 text-xs text-green-600 hover:underline"
                        >
                          Run
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
