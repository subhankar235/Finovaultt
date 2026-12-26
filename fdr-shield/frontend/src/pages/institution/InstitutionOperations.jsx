import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { client } from '../../api/client';
import AiAvatar from '../../components/ai/AiAvatar';
import { EmptyState, ErrorState, LoadingState, LiveStatus, DataOriginBadge, useToast } from '../../components/common/PageStates';
import StatusPill from '../../components/common/StatusPill';
import { formatDate, formatINR } from '../../utils/format';
import { getPresignedUrl } from '../../api/fdr.api';
import { useLiveStream } from '../../hooks/useLiveStream';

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
    <article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Observations</h2>{report.isLoading?<LoadingState label="Loading observations"/>:!discrepancies.length?<EmptyState title="No observations recorded">Verification observations will appear here when available.</EmptyState>:<ul className="mt-3 space-y-2">{discrepancies.map((d,i)=><li key={d.id||i} className="rounded-xl border bg-white p-5 text-sm"><b>{d.field || d.field_name}</b> · {d.severity || 'review'}<p>Declared: {d.declared_value ?? 'Not found in document'} · Extracted: {d.extracted_value ?? 'Not found in document'}</p></li>)}</ul>}</article>
    <article className="rounded-xl border bg-slate-50 p-5"><h2 className="font-semibold">Optional review recommendation</h2><p className="mt-1 text-xs text-slate-600">Deterministic fallback; advisory only. It cannot change status or determine authenticity.</p>{advisory.isLoading?<p role="status" className="mt-2 text-sm">Checking review rules…</p>:advisory.isError?<ErrorState error={advisory.error} onRetry={()=>advisory.refetch()} label="Could not load advisory"/>:advisory.data?.recommendations?.length?<div className="mt-3 space-y-2">{advisory.data.recommendations.map((item)=>(
      <div key={item.fdr_id} className="rounded-lg border bg-white p-3"><p className="font-semibold">{item.recommendation}</p><p className="mt-1 text-xs text-slate-600">Rule: {item.details.reason_codes.join(', ')} · No authorization effect</p>{item.is_synthetic&&<DataOriginBadge isSynthetic/>}</div>
    ))}</div>:<p className="mt-2 text-sm text-slate-700">No deterministic review rule suggests an unusual pattern.</p>}</article>
    <article className="rounded-xl border bg-white p-5"><h2 className="font-semibold">Case timeline</h2>{workflowList.isError?<ErrorState error={workflowList.error} onRetry={()=>workflowList.refetch()} label="Could not load case timeline"/>:workflowDetail.isLoading?<LoadingState label="Loading case timeline"/>:workflowDetail.isError?<ErrorState error={workflowDetail.error} onRetry={()=>workflowDetail.refetch()} />:!workflowDetail.data?.events?.length?<EmptyState title="Timeline is being initialized">Case events will be shown as the workflow advances.</EmptyState>:<ol className="mt-3 space-y-3">{workflowDetail.data.events.map((event)=><li key={event.id} className="border-l-2 border-indigo-300 pl-3"><p className="font-medium">{event.event_type}</p><p className="text-xs text-slate-600">{new Date(event.received_at).toLocaleString()}</p></li>)}</ol>}</article>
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

export function InstitutionAssistant(){
 const[open,setOpen]=useState(false),[message,setMessage]=useState(''),[items,setItems]=useState([]),[busy,setBusy]=useState(false),[error,setError]=useState(null),[conversationId,setConversationId]=useState(null),[pendingConfirm,setPendingConfirm]=useState(null);
 const opener=useRef(null),messageInput=useRef(null);
 useEffect(()=>{if(!open)return;messageInput.current?.focus();const onKey=e=>{if(e.key==='Escape')setOpen(false)};window.addEventListener('keydown',onKey);return()=>{window.removeEventListener('keydown',onKey);opener.current?.focus?.()}},[open]);

 async function send(e){
   e.preventDefault();
   if(!message.trim())return;
   const text=message.trim();
   setItems(x=>[...x,{role:'user',text}]);
   setMessage('');
   setBusy(true);
   setError(null);
   try{
     const{data}=await client.post('/institution/assistant/messages',{message:text,conversation_id:conversationId});
     setConversationId(data.conversation_id||conversationId);
     setItems(x=>[...x,{
       role:'assistant',
       text:data.reply,
       source_tag:data.source_tag,
       next_action:data.next_action,
       citations:data.citations,
       execution_status:data.execution_status,
       execution_status_detail:data.execution_status_detail,
       tool_results:data.tool_results,
       requires_confirmation:data.requires_confirmation,
       pending_confirm: data.requires_confirmation ? data.tool_results?.find(r=>r.status==='confirmation_required')?.data : null,
     }]);
     if(data.requires_confirmation){
       setPendingConfirm(data.tool_results?.find(r=>r.status==='confirmation_required')?.data);
     }
   }catch(x){setError(x);}finally{setBusy(false)}
 }

 async function handleConfirm(approved){
   if(!pendingConfirm)return;
   const confirmation_token = pendingConfirm.confirmation_token;
   setBusy(true);
   try{
     const{data}=await client.post('/institution/assistant/messages',{
       message: `Confirm: ${pendingConfirm.tool_name}`,
       conversation_id: conversationId,
       confirmation_token: confirmation_token,
       idempotency_key: crypto.randomUUID(),
       approved: approved,
     });
     setConversationId(data.conversation_id||conversationId);
     setItems(x=>[...x,{
       role:'assistant',
       text:data.reply,
       source_tag:data.source_tag,
       next_action:data.next_action,
       citations:data.citations,
       execution_status:data.execution_status,
       execution_status_detail:data.execution_status_detail,
       tool_results:data.tool_results,
     }]);
     setPendingConfirm(null);
   }catch(x){setError(x);}finally{setBusy(false)}
 }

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
       <div className="flex items-center justify-between border-b p-4">
        <div>
         <AiAvatar size="md" isActive={busy} className="mr-4" />
         <div>
          <h2 className="font-bold">Institution assistant</h2>
          <p className="text-xs text-slate-600">Case context is limited to your institution</p>
         </div>
         <button
          onClick={()=>setOpen(false)}
          aria-label="Close assistant"
          className="rounded border px-3 py-1"
         >
          Close
         </button>
        </div>
       </div>
       <div className="flex-1 space-y-3 overflow-auto p-4" aria-live="polite">
        {!items.length&&(
         <p className="text-sm text-slate-600">
          Ask about case status, actions, discrepancies, deadlines, renewals, or release requirements.
         </p>
        )}
        {items.map((m,i)=>{
          const statusColor = m.execution_status === 'completed' ? 'text-emerald-700 bg-emerald-50' :
                             m.execution_status === 'awaiting_confirmation' ? 'text-amber-700 bg-amber-50' :
                             m.execution_status === 'partial_failure' || m.execution_status === 'missing_arguments' ? 'text-rose-700 bg-rose-50' :
                             'text-slate-600 bg-slate-100';
          return (
           <article key={i} className={`rounded-lg p-3 ${m.role==='user'?'ml-8 bg-indigo-50':'mr-4'}`}>
            <p className="whitespace-pre-wrap text-sm">{m.text}</p>
            {m.source_tag && (
             <p className="mt-1 text-xs text-slate-500"><span className="font-semibold">Source:</span> {m.source_tag}</p>
            )}
            {m.next_action&&(
             <p className="mt-2 border-t pt-2 text-sm"><b>Next action:</b> {m.next_action}</p>
            )}
            {m.execution_status && (
             <p className={`mt-1 text-xs font-semibold ${statusColor}`}>
              Execution: {m.execution_status}{m.execution_status_detail ? ` · ${m.execution_status_detail}` : ''}
             </p>
            )}
            {m.citations?.length && (
             <div className="mt-2 border-t pt-2">
              <p className="text-xs font-semibold text-slate-600">Sources:</p>
              <ul className="mt-1 text-xs text-slate-600 space-y-1">
               {m.citations.map((c,ci)=><li key={ci} className="pl-2">{c.source_reference || c.citation_id || ci+1}</li>)}
              </ul>
             </div>
            )}
            {m.tool_results?.length && (
             <div className="mt-2 border-t pt-2">
              <p className="text-xs font-semibold text-slate-600">Tool results:</p>
              <ul className="mt-1 text-xs text-slate-600 space-y-1">
               {m.tool_results.map((r,ri)=><li key={ri} className="pl-2">
                <b>{r.tool_name}:</b> {r.status}{r.error ? ` · ${r.error}` : ''}
               </li>)}
              </ul>
             </div>
            )}
            {m.requires_confirmation && m.pending_confirm && (
             <div className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3">
              <p className="text-xs font-semibold text-amber-800">Confirmation required</p>
              <p className="text-xs text-amber-700 mt-1">{m.pending_confirm.tool_name || 'Action'} requires your explicit approval.</p>
              <div className="mt-2 flex gap-2">
               <button onClick={()=>handleConfirm(true)} className="flex-1 rounded bg-emerald-600 px-3 py-1.5 text-xs text-white">Approve</button>
               <button onClick={()=>handleConfirm(false)} className="flex-1 rounded bg-rose-600 px-3 py-1.5 text-xs text-white">Reject</button>
              </div>
              {m.pending_confirm.expires_at && (
               <p className="text-[10px] text-amber-600 mt-1">Expires: {m.pending_confirm.expires_at}</p>
              )}
             </div>
           )}
           </article>
          );
        })}
        {busy&&<p role="status">Assistant is checking your institution’s records…</p>}
        {error&&<ErrorState error={error} label="Assistant request failed" />}
       </div>
       <form onSubmit={send} className="flex gap-2 border-t p-4">
        <label className="sr-only" htmlFor="assistant-message">Message</label>
        <input
         ref={messageInput}
         id="assistant-message"
         value={message}
         onChange={e=>setMessage(e.target.value)}
         className="min-w-0 flex-1 rounded-lg border p-3"
         placeholder="Ask about one of your FDRs"
        />
        <button
         disabled={busy||!message.trim()}
         className="rounded-lg bg-indigo-950 px-4 font-semibold text-white"
        >
         Send
        </button>
       </form>
      </aside>
     </div>
    )}
   </>
 );
}
