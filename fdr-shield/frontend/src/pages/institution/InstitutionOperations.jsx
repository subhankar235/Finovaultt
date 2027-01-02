import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { client } from '../../api/client';
import { AlertCircle, RefreshCw } from 'lucide-react';
import AiAvatar from '../../components/ai/AiAvatar';
import AIResponseRenderer from '../../components/command/AIResponseRenderer';
import AnswerSkeleton from '../../components/command/AnswerSkeleton';
import { cleanReply, isCanceledRequest, userFacingError } from '../../utils/assistantMessages';
import { EmptyState, ErrorState, LoadingState, LiveStatus, DataOriginBadge, useToast } from '../../components/common/PageStates';
import StatusPill from '../../components/common/StatusPill';
import { formatDate, formatINR } from '../../utils/format';
import { getPresignedUrl } from '../../api/fdr.api';
import { useLiveStream } from '../../hooks/useLiveStream';
import DiscrepancyList from '../../components/fdr/DiscrepancyList';

export function InstitutionFdrDetail() {
  const { id } = useParams();
  const qc = useQueryClient(); const toast = useToast();
  const detail = useQuery({ queryKey: ['institution-fdr', id], queryFn: () => client.get(`/fdrs/${id}`).then(r => r.data), refetchInterval: 10000 });
  const report = useQuery({ queryKey: ['institution-report', id], queryFn: () => client.get(`/verification/${id}/report`).then(r => r.data), refetchInterval: 10000 });
  const advisory = useQuery({ queryKey: ['institution-ml-advisory', id], queryFn: () => client.get('/institution/ml/recommendations',{params:{fdr_id:Number(id)}}).then(r=>r.data) });
  const workflowList = useQuery({ queryKey: ['institution-workflows'], queryFn: () => client.get('/workflows').then(r => r.data), refetchInterval: 15000 });
  const workflow = (Array.isArray(workflowList.data) ? workflowList.data : []).find(item => String(item.fdr_id) === String(id));
  const onWorkflowEvent = useCallback(() => { qc.invalidateQueries({ queryKey: ['institution-workflow-detail', workflow?.id] }); qc.invalidateQueries({ queryKey: ['institution-fdr', id] }); }, [qc, workflow?.id, id]);
  const live = useLiveStream(workflow?.id ? `/workflows/${workflow.id}/stream` : null, ['state.changed','node.succeeded','node.failed','CORRECTION_RECEIVED','OFFICIAL_FDR_DECISION','RELEASE_APPROVED','RELEASE_REJECTED'], onWorkflowEvent, 3000);
  const workflowDetail = useQuery({ queryKey: ['institution-workflow-detail', workflow?.id], queryFn: () => client.get(`/workflows/${workflow.id}`).then(r => r.data), enabled: Boolean(workflow?.id), refetchInterval: live.sseActive ? 15000 : 3000 });
  const documents = useQuery({ queryKey: ['institution-document', id], queryFn: () => getPresignedUrl(id), enabled: Boolean(id) });
  const attachScan = useMutation({
    mutationFn: file => {
      const body = new FormData();
      body.append('file', file);
      return client.post(`/documents/${id}?doc_type=fdr_scan`, body);
    },
    onSuccess: () => {
      toast('Scan uploaded. Verification is being retried.');
      qc.invalidateQueries({ queryKey: ['institution-document', id] });
      qc.invalidateQueries({ queryKey: ['institution-fdr', id] });
      qc.invalidateQueries({ queryKey: ['institution-report', id] });
    },
  });
  const correction = useMutation({ mutationFn: file => { const body = new FormData(); body.append('file', file); return client.post(`/documents/${id}?doc_type=fdr_scan`, body); },
    onSuccess: () => { toast('Corrected document uploaded. Workflow resumed.'); qc.invalidateQueries({ queryKey: ['institution-fdr', id] }); qc.invalidateQueries({ queryKey: ['institution-workflows'] }); } });
  if (detail.isLoading) return <LoadingState label="Loading FDR case"/>;
  if (detail.isError) return <ErrorState error={detail.error} onRetry={() => detail.refetch()} label="Unable to load FDR case"/>;
  const fdr = detail.data, discrepancies = report.data?.discrepancies || [];
  const ocrResult = report.data?.ocr;
  const needsOcrRetry = !ocrResult || ocrResult.confidence <= 0;
  return <section className="space-y-5">
    <header className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-sm text-slate-600">FDR case</p><h1 className="text-3xl font-bold">{fdr.fdr_number}</h1>{fdr.is_synthetic&&<DataOriginBadge isSynthetic/>}</div><div className="flex items-center gap-2"><StatusPill status={fdr.lifecycle_state || fdr.status}/><LiveStatus active={live.sseActive}/></div></header>
    <div className="grid gap-4 md:grid-cols-2"><article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Deposit details</h2><dl className="mt-3 grid grid-cols-2 gap-3 text-sm"><dt>Bank</dt><dd>{fdr.bank_name}</dd><dt>Amount</dt><dd>{formatINR(fdr.amount)}</dd><dt>Issue date</dt><dd>{formatDate(fdr.issue_date)}</dd><dt>Maturity</dt><dd>{formatDate(fdr.maturity_date)}</dd><dt>Workflow</dt><dd>{fdr.execution_state || 'not available'}</dd></dl>{report.isError&&<ErrorState error={report.error} onRetry={()=>report.refetch()} label="Unable to load verification observations"/>}</article>
      <article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Document preview</h2>{documents.isLoading?<LoadingState label="Loading document"/>:documents.isError&&documents.error.response?.status===404?<><p className="mt-2 text-sm text-amber-900">No receipt scan is attached to this FDR yet. Upload it here to save it to this existing case.</p><label className="mt-3 block text-sm font-medium">Attach receipt scan<input type="file" accept="application/pdf,image/jpeg,image/png" onChange={e=>e.target.files?.[0]&&attachScan.mutate(e.target.files[0])} className="mt-2 block w-full rounded border p-2"/></label></>:documents.isError?<ErrorState error={documents.error} onRetry={()=>documents.refetch()} />:<><iframe title={`FDR scan for ${fdr.fdr_number}`} src={documents.data?.url} className="mt-3 h-72 w-full rounded border"/>{!report.isLoading&&!report.isError&&needsOcrRetry&&<div className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3"><p className="text-sm text-amber-900">No usable OCR extraction is available. Upload the scan again to save a new version and retry verification.</p><label className="mt-2 block text-sm font-medium">Replace scan and retry extraction<input type="file" accept="application/pdf,image/jpeg,image/png" onChange={e=>e.target.files?.[0]&&attachScan.mutate(e.target.files[0])} className="mt-2 block w-full rounded border bg-white p-2"/></label></div>}</>}{attachScan.isPending&&<p role="status" className="mt-2 text-sm">Saving scan and queuing verification…</p>}{attachScan.isError&&<ErrorState error={attachScan.error} label="Scan was not saved; choose the file again"/>}</article></div>
    {report.isLoading?<article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Observations</h2><LoadingState label="Loading observations"/></article>:report.isError?<article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Observations</h2><ErrorState error={report.error} onRetry={()=>report.refetch()} label="Unable to load verification observations"/></article>:<DiscrepancyList title="Observations" items={discrepancies} emptyTitle="No observations recorded" emptyText="Verification observations will appear here when available."/>}
    <article className="rounded-xl border bg-slate-50 p-5"><h2 className="font-semibold">Optional review recommendation</h2><p className="mt-1 text-xs text-slate-600">Advisory only. It cannot change status or determine authenticity.</p>{advisory.isLoading?<p role="status" className="mt-2 text-sm">Checking review rules…</p>:advisory.isError?<div role="status" className="mt-2 rounded-lg border border-slate-200 bg-white p-3 text-sm text-slate-700"><p>Review recommendation is unavailable right now. This does not affect verification or case status.</p><button type="button" onClick={()=>advisory.refetch()} className="mt-2 rounded border px-3 py-1 text-xs font-semibold">Retry recommendation</button></div>:advisory.data?.recommendations?.length?<div className="mt-3 space-y-2">{advisory.data.recommendations.map((item)=>(
      <div key={item.fdr_id} className="rounded-lg border bg-white p-3"><p className="font-semibold">{item.recommendation}</p><p className="mt-1 text-xs text-slate-600">Rule: {item.details.reason_codes.join(', ')} · No authorization effect</p>{item.is_synthetic&&<DataOriginBadge isSynthetic/>}</div>
    ))}</div>:<p className="mt-2 text-sm text-slate-700">No deterministic review rule suggests an unusual pattern.</p>}</article>
    <article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Case timeline</h2>{workflowList.isError?<ErrorState error={workflowList.error} onRetry={()=>workflowList.refetch()} label="Could not load case timeline"/>:workflowList.isLoading?<LoadingState label="Loading case timeline"/>:workflowDetail.isLoading?<LoadingState label="Loading case timeline"/>:workflowDetail.isError?<ErrorState error={workflowDetail.error} onRetry={()=>workflowDetail.refetch()} />:!workflowDetail.data?.events?.length?<EmptyState title="Timeline is being initialized">Case events will be shown as the workflow advances.</EmptyState>:<ol className="mt-3 space-y-3">{workflowDetail.data.events.map((event)=><li key={event.id} className="border-l-2 border-indigo-300 pl-3"><p className="font-medium">{event.event_type}</p><p className="text-xs text-slate-600">{new Date(event.received_at).toLocaleString()}</p></li>)}</ol>}</article>
    {['correction_required','awaiting_institution','validation_failed','mismatch'].includes((fdr.lifecycle_state||fdr.status||'').toLowerCase())&&<article className="rounded-xl border border-amber-300 bg-amber-50 p-5"><h2 className="font-semibold">Submit corrected document</h2><p className="mt-1 text-sm">Uploading a replacement scan resumes the correction workflow.</p><label className="mt-3 block text-sm">Corrected FDR scan<input type="file" accept="application/pdf,image/jpeg,image/png" onChange={e=>e.target.files?.[0]&&correction.mutate(e.target.files[0])} className="mt-2 block w-full rounded border bg-white p-2"/></label>{correction.isPending&&<p role="status">Uploading correction…</p>}{correction.isError&&<ErrorState error={correction.error} label="Correction upload failed; choose the file again"/>}</article>}
    <Link to="/institution/fdrs" className="inline-flex rounded-lg border bg-white px-4 py-2 text-sm font-semibold">Back to FDRs</Link>
  </section>;
}

export function InstitutionRenewals() {
  const qc=useQueryClient(),toast=useToast();
  const [selectedFdr,setSelectedFdr]=useState(null);
  const fdrs=useQuery({queryKey:['fdrs'],queryFn:()=>client.get('/fdrs').then(r=>r.data),refetchInterval:15000});
  const renewals=useQuery({queryKey:['renewals'],queryFn:()=>client.get('/renewals').then(r=>r.data),refetchInterval:15000});
  const create=useMutation({mutationFn:({new_fdr_number,bank_name,branch,amount,issue_date,maturity_date,holder,reason,idempotency_key,original_fdr_id})=>client.post('/renewals',{new_fdr_number,bank_name,branch,amount,issue_date,maturity_date,holder,reason,idempotency_key,original_fdr_id}).then(r=>r.data),onSuccess:()=>{toast('Renewal request submitted.');qc.invalidateQueries({queryKey:['fdrs']});qc.invalidateQueries({queryKey:['renewals']});setSelectedFdr(null);}});
  const uploadDoc=useMutation({mutationFn:({fdrId,file})=>{const body=new FormData();body.append('file',file);return client.post(`/documents/${fdrId}?doc_type=fdr_scan`,body).then(r=>r.data)},onSuccess:()=>{toast('Renewal document uploaded.');qc.invalidateQueries({queryKey:['renewals']});}});
  const rows=Array.isArray(fdrs.data)?fdrs.data:[];
  const renewalRows=Array.isArray(renewals.data)?renewals.data:[];

  const pendingRenewalFdrIds=new Set(renewalRows.filter(r=>r.status==='submitted'||r.status==='under_review').map(r=>r.original_fdr_id));
  const replacedFdrIds=new Set(rows.filter(f=>f.replaces_fdr_id).map(f=>f.replaces_fdr_id));
  const candidates=rows.filter(f=>
    ['verified','accepted'].includes((f.lifecycle_state||fdr.status||'').toLowerCase())
    &&!pendingRenewalFdrIds.has(f.id)
    &&!replacedFdrIds.has(f.id)
  );

  return (
    <section><h1 className="text-3xl font-bold">Renewals</h1><p className="mb-5 mt-1 text-slate-600">Request replacement deposits before maturity and follow replacement case status.</p>
    {fdrs.isLoading?<LoadingState label="Loading renewal cases"/>:fdrs.isError?<ErrorState error={fdrs.error} onRetry={()=>fdrs.refetch()}/>:
    <div className="space-y-6">
      <div>
        <h2 className="mb-3 text-xl font-semibold">Request Renewal</h2>
        <p className="text-sm text-slate-600">Select a verified, matured deposit to request a replacement.</p>
        {candidates.length===0?<EmptyState title="No eligible deposits for renewal">Verified FDRs approaching maturity will appear here. A pending renewal request blocks additional requests for the same FDR.</EmptyState>:
        <div className="space-y-3">{candidates.map((f)=>(
          <RenewalCard key={f.id} fdr={f} busy={create.isPending&&selectedFdr===f.id} onSelect={()=>setSelectedFdr(f.id)}/>
        ))}</div>}
        {selectedFdr&&<RenewalForm fdr={rows.find(f=>f.id===selectedFdr)} busy={create.isPending} onSubmit={body=>create.mutate({...body,original_fdr_id:selectedFdr})} onCancel={()=>setSelectedFdr(null)} uploadDoc={file=>uploadDoc.mutate({fdrId:selectedFdr,file})}/>}
      </div>
      <div>
        <h2 className="mb-3 text-xl font-semibold">Renewal History</h2>
        {renewalRows.length===0?<EmptyState title="No renewal requests yet">Submitted renewal requests will be shown here with their status.</EmptyState>:
        <div className="overflow-x-auto rounded-xl border bg-white"><table className="w-full min-w-[700px] text-left text-sm"><thead className="bg-slate-50"><tr>{['Original FDR','Replacement','Amount','Maturity','Status','Requested'].map((x)=> (
          <th key={x} className="p-3">{x}</th>
        ))}</tr></thead><tbody>{renewalRows.map((r)=>(
          <tr key={r.id} className="border-t"><td className="p-3">#{r.original_fdr_id}</td><td className="p-3">{r.replacement_fdr_id?<span className="font-semibold">#{r.replacement_fdr_id}</span>:'—'}</td><td className="p-3">{formatINR(r.amount)}</td><td className="p-3">{formatDate(r.maturity_date)}</td><td className="p-3"><StatusPill status={r.status}/></td><td className="p-3 text-sm">{r.created_at?new Date(r.created_at).toLocaleString():'—'}</td></tr>
        ))}</tbody></table></div>}
        </div>
      </div>
    }
    {create.isError&&<ErrorState error={create.error} label="Renewal was not accepted; check eligibility and retry"/>}
    {uploadDoc.isError&&<ErrorState error={uploadDoc.error} label="Document upload failed"/>}</section>
  );
}
function RenewalCard({fdr,busy,onSelect}){return <article className="rounded-xl border bg-white p-5"><div className="flex flex-wrap justify-between gap-2"><div><h2 className="font-semibold">{fdr.fdr_number}</h2><p className="text-sm text-slate-600">Matures {formatDate(fdr.maturity_date)} · {formatINR(fdr.amount)}</p></div><StatusPill status={fdr.lifecycle_state||fdr.status}/></div><button onClick={onSelect} className="mt-3 rounded-lg border px-3 py-2 text-sm font-semibold">Request renewal</button></article>;}
function RenewalForm({fdr,busy,onSubmit,onCancel,uploadDoc}){const[files,setFiles]=useState([]);return <article className="rounded-xl border border-amber-300 bg-amber-50 p-5"><div className="flex flex-wrap justify-between gap-2"><div><h2 className="font-semibold">Renewal Request · #{fdr.fdr_number}</h2><p className="text-sm text-slate-600">Enter replacement FDR details and upload supporting documents.</p></div><button onClick={onCancel} className="rounded-lg border px-3 py-2 text-sm">Cancel</button></div><form onSubmit={e=>{e.preventDefault();const d=new FormData(e.currentTarget);onSubmit({new_fdr_number:d.get('new_fdr_number'),bank_name:d.get('bank_name'),branch:d.get('branch'),amount:Number(d.get('amount')),issue_date:d.get('issue_date'),maturity_date:d.get('maturity_date'),holder:d.get('holder'),reason:d.get('reason'),idempotency_key:crypto.randomUUID(),original_fdr_id:fdr.id})}} className="mt-4 grid gap-3 sm:grid-cols-4"><label className="text-sm">New FDR number<input name="new_fdr_number" required className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Bank name<input name="bank_name" defaultValue={fdr.bank_name} required className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Branch<input name="branch" defaultValue={fdr.branch} className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Amount<input name="amount" type="number" step="0.01" defaultValue={fdr.amount} required className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Issue date<input name="issue_date" type="date" required className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Maturity date<input name="maturity_date" type="date" required className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Holder<input name="holder" className="mt-1 w-full rounded border p-2"/></label><label className="text-sm">Reason<textarea name="reason" rows={2} className="mt-1 w-full rounded border p-2"/></label><label className="sm:col-span-4 text-sm">Supporting document<input type="file" accept="application/pdf,image/jpeg,image/png" onChange={e=>e.target.files?.[0]&&setFiles([e.target.files[0]])} className="mt-1 w-full rounded border p-2"/></label>{files.length>0&&<p className="text-sm text-amber-800 mt-1">{files[0].name} ({Math.round(files[0].size/1024)} KB)</p>}
      <div className="sm:col-span-4"><button disabled={busy} className="rounded-lg bg-indigo-950 px-4 py-2 text-white sm:col-span-4">{busy?'Submitting…':'Submit renewal request'}</button></div></form>
    {files.length>0&&<div className="mt-3"><p className="text-sm text-amber-800">Document will be uploaded with the renewal request.</p><button onClick={()=>uploadDoc(files[0]).then(()=>setFiles([]))} className="rounded-lg border border-amber-300 px-3 py-2 text-sm text-amber-800">Upload document now</button></div>}
  </article>;}

export function InstitutionNotifications(){
 const q=useQuery({queryKey:['institution-notifications'],queryFn:()=>client.get('/notifications').then(r=>r.data),refetchInterval:15000});
 const [read,setRead]=useState(()=>{try{return JSON.parse(localStorage.getItem('fdr-read-notifications')||'[]')}catch{return[]}});
 const rows=Array.isArray(q.data)?q.data:[];
 function mark(id){const next=[...new Set([...read,id])];setRead(next);localStorage.setItem('fdr-read-notifications',JSON.stringify(next));}
 return <section><h1 className="mb-5 text-3xl font-bold">Notifications</h1>{q.isLoading?<LoadingState label="Loading notifications"/>:q.isError?<ErrorState error={q.error} onRetry={()=>q.refetch()}/>:rows.length===0?<EmptyState title="You’re all caught up">Workflow and maturity updates will appear here.</EmptyState>:<ul className="space-y-3">{rows.map(n=><li key={n.id} className={`rounded-xl border bg-white p-4 ${read.includes(n.id)?'opacity-70':''}`}><div className="flex flex-wrap justify-between gap-2"><div><h2 className="font-semibold">{n.stage||n.type||'FDR update'} · FDR #{n.fdr_id}</h2><p className="text-sm text-slate-600">{n.status} · {n.channel} {n.sent_at?`· ${formatDate(n.sent_at)}`:''}</p></div>{!read.includes(n.id)&&<button onClick={()=>mark(n.id)} className="rounded border px-3 py-1.5 text-sm">Mark read</button>}</div></li>)}</ul>}</section>;
}

const makeKey = () => (typeof crypto !== 'undefined' && crypto.randomUUID
  ? crypto.randomUUID()
  : `${Date.now()}-${Math.random().toString(36).slice(2)}`);

const formatExpiry = (value) => {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toLocaleString();
};

export function InstitutionAssistant(){
 const [open,setOpen]=useState(false);
 const [message,setMessage]=useState('');
 const [items,setItems]=useState([]);
 const [busy,setBusy]=useState(false);
 const [error,setError]=useState(null);
 const [stopped,setStopped]=useState(false);
 const [conversationId,setConversationId]=useState(null);
 const [pendingConfirm,setPendingConfirm]=useState(null);
 const opener=useRef(null),messageInput=useRef(null),abortRef=useRef(null),inFlightRef=useRef(false);
 useEffect(()=>{if(!open)return;messageInput.current?.focus();const onKey=e=>{if(e.key==='Escape')setOpen(false)};window.addEventListener('keydown',onKey);return()=>{window.removeEventListener('keydown',onKey);opener.current?.focus?.()}},[open]);
 useEffect(()=>()=>{abortRef.current?.abort?.()},[]);

 async function runRequest({ text, appendUser = true, confirmPayload = null }){
   if(inFlightRef.current) return;
   if(appendUser && text){
     setItems(x=>[...x,{key:makeKey(),role:'user',text}]);
   }
   if(!confirmPayload) setPendingConfirm(null);
   setError(null);
   setStopped(false);
   const controller=new AbortController();
   abortRef.current=controller;
   inFlightRef.current=true;
   setBusy(true);
   try{
     const body = confirmPayload || { message: text, conversation_id: conversationId };
     const { data } = await client.post('/institution/assistant/messages', body, { signal: controller.signal });
     if(controller.signal.aborted) return;
     const nextConversationId = data?.conversation_id || conversationId;
     if(nextConversationId) setConversationId(nextConversationId);
     const confirmation = data?.requires_confirmation
       ? data.tool_results?.find(r=>r.status==='confirmation_required' && r.data?.confirmation_token)?.data || null
       : null;
     const replyText = cleanReply(data?.reply);
     setItems(x=>[...x,{key:makeKey(),role:'assistant',text:replyText}]);
     setPendingConfirm(confirmation);
   }catch(x){
     if(isCanceledRequest(x) || controller.signal.aborted){
       setStopped(true);
       return;
     }
     setError({
       message: userFacingError(x, 'The assistant could not complete that request. Please try again.'),
       retry: () => runRequest({ text, appendUser: false, confirmPayload }),
     });
   }finally{
     if(abortRef.current===controller) abortRef.current=null;
     inFlightRef.current=false;
     setBusy(false);
   }
 }

 function send(e){
   e.preventDefault();
   if(busy || inFlightRef.current) return;
   const text=message.trim();
   if(!text) return;
   setMessage('');
   runRequest({ text });
 }

 function handleConfirm(approved){
   if(!pendingConfirm || busy || inFlightRef.current || !pendingConfirm.confirmation_token) return;
   runRequest({
     text: '',
     appendUser: false,
     confirmPayload: {
       message: approved ? 'Confirm this action' : 'Reject this action',
       conversation_id: conversationId,
       confirmation_token: pendingConfirm.confirmation_token,
       idempotency_key: makeKey(),
       approved,
     },
   });
 }

 function cancelActive(){
   abortRef.current?.abort();
 }

 const expiryLabel = formatExpiry(pendingConfirm?.expires_at);

 return (
   <>
    <button
     ref={opener}
     aria-label="Open institution assistance"
     onClick={()=>setOpen(true)}
     className="fixed bottom-5 right-5 z-30 rounded-full bg-indigo-950 px-5 py-3 font-semibold text-white shadow-lg"
    >
     Ask assistant
    </button>
    {open&&(
     <div
      className="fixed inset-0 z-40 flex justify-end bg-slate-950/30"
      onMouseDown={e=>e.target===e.currentTarget&&setOpen(false)}
     >
      <aside
       role="dialog"
       aria-modal="true"
       aria-label="Institution assistance"
       className="flex h-full w-full max-w-lg flex-col bg-white shadow-2xl"
      >
       <div className="flex items-center justify-between gap-3 border-b p-4">
        <div className="flex min-w-0 items-center gap-3">
         <div className="shrink-0"><AiAvatar size="sm" status={busy ? 'active' : 'idle'} /></div>
         <div className="min-w-0">
          <h2 className="font-bold">Institution assistant</h2>
          <p className="text-xs text-slate-600">Answers are limited to your institution’s records</p>
         </div>
        </div>
        <button
         type="button"
         onClick={()=>setOpen(false)}
         aria-label="Close assistant"
         className="shrink-0 rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
        >
         Close
        </button>
       </div>
       <div className="flex-1 space-y-3 overflow-y-auto overflow-x-hidden p-4" aria-live="polite">
        {!items.length&&!busy&&!error&&(
         <p className="text-sm text-slate-600">
          Ask about case status, actions, discrepancies, deadlines, renewals, or release requirements.
         </p>
        )}
        {items.map(m=>(
          <article key={m.key} className={`min-w-0 rounded-xl p-3 ${m.role==='user'?'ml-8 bg-indigo-50 text-slate-800':'mr-4 border border-slate-200 bg-white shadow-sm'}`}>
            {m.role==='user'
              ? <p className="whitespace-pre-wrap break-words text-sm">{m.text}</p>
              : <AIResponseRenderer content={m.text} />}
          </article>
        ))}
        {pendingConfirm && !busy && (
          <div className="rounded-xl border border-amber-300 bg-amber-50 p-4">
            <p className="text-sm font-semibold text-amber-900">Approve this action?</p>
            <p className="mt-1 text-sm text-amber-800">This changes information in your institution’s records and needs your explicit approval before it can continue.</p>
            {expiryLabel && <p className="mt-1 text-xs text-amber-700">This approval request expires {expiryLabel}.</p>}
            <div className="mt-3 flex gap-2">
              <button type="button" onClick={()=>handleConfirm(true)} className="flex-1 rounded-lg bg-emerald-600 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-700">Approve</button>
              <button type="button" onClick={()=>handleConfirm(false)} className="flex-1 rounded-lg bg-rose-600 px-3 py-2 text-sm font-semibold text-white hover:bg-rose-700">Reject</button>
            </div>
          </div>
        )}
        {busy && <AnswerSkeleton className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm" />}
        {error && (
          <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-sm text-rose-950">
            <div className="flex items-start gap-2">
              <AlertCircle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p>{error.message}</p>
                {error.retry && !busy && (
                  <button type="button" onClick={()=>error.retry?.()} className="mt-2 inline-flex items-center gap-1.5 rounded-lg border border-rose-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-rose-900 hover:bg-rose-100">
                    <RefreshCw size={13} aria-hidden="true" /> Try again
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
        {stopped && !busy && (
          <p role="status" className="rounded-lg bg-slate-100 px-3 py-2 text-xs text-slate-600">Response stopped. You can ask again whenever you are ready.</p>
        )}
       </div>
       <form onSubmit={send} className="flex gap-2 border-t p-4">
        <label className="sr-only" htmlFor="assistant-message">Message</label>
        <input
         ref={messageInput}
         id="assistant-message"
         value={message}
         onChange={e=>setMessage(e.target.value)}
         disabled={busy}
         className="min-w-0 flex-1 rounded-lg border p-3 text-sm disabled:bg-slate-50"
         placeholder="Ask about one of your FDRs"
        />
        {busy ? (
          <button
           type="button"
           onClick={cancelActive}
           aria-label="Stop response"
           className="rounded-lg border border-slate-300 px-4 font-semibold text-slate-700 hover:bg-slate-50"
          >
           Stop
          </button>
        ) : (
          <button
           type="submit"
           disabled={!message.trim()}
           className="rounded-lg bg-indigo-950 px-4 font-semibold text-white disabled:opacity-50"
          >
           Send
          </button>
        )}
       </form>
      </aside>
     </div>
    )}
   </>
 );
}
