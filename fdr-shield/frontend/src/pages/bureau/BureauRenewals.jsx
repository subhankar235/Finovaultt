import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { client } from '../../api/client';
import { EmptyState, ErrorState, LoadingState, useToast } from '../../components/common/PageStates';
import StatusPill from '../../components/common/StatusPill';
import ConfirmDialog from '../../components/common/ConfirmDialog';

export default function BureauRenewals() {
  const qc = useQueryClient();
  const toast = useToast();
  const [pendingDecision, setPendingDecision] = useState(null);
  const [decisionRationale, setDecisionRationale] = useState('');
  const query = useQuery({ queryKey: ['bureau-renewals'], queryFn: () => client.get('/renewals').then(r => r.data), refetchInterval: 10000 });
  const decide = useMutation({
    mutationFn: ({ id, decision: value, remarks }) => client.post(`/renewals/${id}/decision`, { decision: value, remarks, idempotency_key: crypto.randomUUID() }),
    onSuccess: () => {
      toast('Renewal decision recorded.');
      qc.invalidateQueries({ queryKey: ['bureau-renewals'] });
      setPendingDecision(null);
      setDecisionRationale('');
    },
  });
  if (query.isLoading) return <LoadingState label="Loading renewal requests" />;
  if (query.error) return <ErrorState error={query.error} onRetry={() => query.refetch()} label="Renewal requests could not be loaded" />;
  const rows = Array.isArray(query.data) ? query.data : [];
  return (
    <section>
      <p className="text-sm font-semibold uppercase tracking-wide text-indigo-700">AICTE Bureau</p>
      <h1 className="mb-2 mt-1 text-3xl font-bold">Renewal Reviews</h1>
      <p className="mb-6 text-slate-600">Review institution renewal requests for matured, verified deposits.</p>
      {!rows.length ? (
        <EmptyState title="No renewal requests">Institution renewal requests will appear here for review.</EmptyState>
      ) : (
        <div className="space-y-4">
          {rows.map((item) => (
            <article key={item.id} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">Request #{item.id}</p>
                  <h2 className="mt-1 font-semibold">FDR #{item.original_fdr_id}</h2>
                  {item.replacement_fdr_id && <p className="mt-1 text-sm text-slate-700">Replacement FDR: #{item.replacement_fdr_id}</p>}
                  <p className="mt-1 text-sm text-slate-700">{item.reason || 'No request remarks provided'}</p>
                </div>
                <StatusPill status={item.status} />
              </div>
              <div className="mt-4 grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div><p className="text-xs font-semibold text-slate-500">Amount</p><p className="text-sm">{formatINR(item.amount)}</p></div>
                <div><p className="text-xs font-semibold text-slate-500">Maturity</p><p className="text-sm">{item.maturity_date}</p></div>
                <div><p className="text-xs font-semibold text-slate-500">Bank</p><p className="text-sm">{item.bank_name}</p></div>
                <div><p className="text-xs font-semibold text-slate-500">Requested</p><p className="text-sm">{item.created_at ? new Date(item.created_at).toLocaleString() : '—'}</p></div>
              </div>
              {item.status === 'submitted' && (
                <div className="mt-4 flex flex-wrap gap-2">
                  <label className="text-sm font-semibold">Decision rationale</label>
                  <textarea value={decisionRationale} onChange={(e) => setDecisionRationale(e.target.value)} minLength={4} className="mt-1 w-full rounded border p-2" placeholder="Required for audit" />
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button disabled={decide.isPending || decisionRationale.trim().length < 4} onClick={() => setPendingDecision({ id: item.id, decision: 'approved' })} className="rounded-lg bg-emerald-800 px-4 py-2 text-white disabled:opacity-50">Approve renewal</button>
                    <button disabled={decide.isPending || decisionRationale.trim().length < 4} onClick={() => setPendingDecision({ id: item.id, decision: 'rejected' })} className="rounded-lg border border-red-300 px-4 py-2 text-red-900 disabled:opacity-50">Reject renewal</button>
                  </div>
                </div>
              )}
            </article>
          ))}
        </div>
      )}
      {decide.isError && <ErrorState error={decide.error} label="Decision could not be saved" />}
      <ConfirmDialog
        open={Boolean(pendingDecision)}
        title={pendingDecision.decision === 'approved' ? 'Approve Renewal' : 'Reject Renewal'}
        message={pendingDecision.decision === 'approved' ? `Approve renewal request #${pendingDecision.id}? The replacement FDR will become the active verified deposit.` : `Reject renewal request #${pendingDecision.id}? The original FDR monitoring will continue.`}
        onCancel={() => setPendingDecision(null)}
        onConfirm={() => {
          decide.mutate({ id: pendingDecision.id, decision: pendingDecision.decision, remarks: decisionRationale.trim() });
          setPendingDecision(null);
          setDecisionRationale('');
        }}
      />
    </section>
  );
}

function formatINR(amount) {
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(Number(amount || 0));
}
