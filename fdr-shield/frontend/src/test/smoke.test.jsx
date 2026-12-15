import { describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { client } from '../api/client';
import RoleGuard from '../components/common/RoleGuard';
import TrustBadge from '../components/common/TrustBadge';
import SplitViewer from '../components/fdr/SplitViewer';
import Login from '../pages/auth/Login';
import { InstitutionRegister, OfficialRegister } from '../pages/auth/AuthPages';
import FileDropzone from '../components/common/FileDropzone';
import RefundDecisionPanel from '../components/refund/RefundDecisionPanel';
import Sidebar from '../components/layout/Sidebar';
import FdrUploadForm from '../components/fdr/FdrUploadForm';
import SuperAdminSetup from '../pages/auth/SuperAdminSetup';
import DiscrepancyBoard from '../pages/bureau/DiscrepancyBoard';
import InstitutionsList from '../pages/bureau/InstitutionsList';
import ScrutinySplitView from '../pages/bureau/ScrutinySplitView';
import ScrutinyQueue from '../pages/bureau/ScrutinyQueue';
import WorkflowControlRoom from '../pages/bureau/WorkflowControlRoom';
import CommandCenter from '../pages/bureau/CommandCenter';
import { InstitutionFdrDetail } from '../pages/institution/InstitutionOperations';
import AdminAccounts from '../pages/admin/AdminAccounts';
import { AdminAlerts, AdminRoles } from '../pages/admin/AdminPhase12';
import AppRoutes from '../routes/AppRoutes';
import Layout from '../components/layout/Layout';
import { useAuthStore } from '../store/authStore';
import App from '../App';

vi.mock('../api/client', () => ({ client: { post: vi.fn(), get: vi.fn(), patch: vi.fn() } }));

function renderWithQueryClient(ui) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

describe('NidhiTrack UI smoke tests', () => {
  it('guards a route for the configured role', () => {
    useAuthStore.getState().setUser({ role: 'aicte_official' });
    render(<MemoryRouter initialEntries={['/official']}><Routes><Route path="/official" element={<RoleGuard roles={['aicte_official']}><p>Official private</p></RoleGuard>}/></Routes></MemoryRouter>);
    expect(screen.getByText('Official private')).toBeInTheDocument();
  });

  it('shows a semantic trust badge', () => {
    render(<TrustBadge badge="mismatch"/>);
    expect(screen.getByText('Mismatch')).toHaveClass('badge-red');
  });

  it('includes FDRs being processed and loads beyond the first 100 cases in the scrutiny queue', async () => {
    const olderCases=Array.from({length:100},(_,index)=>({
      id:index+1, fdr_number:`OLD-${index+1}`, lifecycle_state:'accepted',
      status:'verified', maturity_date:'2030-01-01', amount:100,
    }));
    client.get.mockImplementation((url,config) => {
      if(url==='/fdrs'){
        return Promise.resolve({data:config.params.page===1?olderCases:[{
          id:101,fdr_number:'NEW-SUBMISSION',lifecycle_state:'extraction_pending',
          status:'submitted',maturity_date:'2030-01-01',amount:100,trust_badge:'self_declared',
        }]});
      }
      if(url==='/workflows/recommendations')return Promise.resolve({data:{recommendations:[]}});
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    renderWithQueryClient(<MemoryRouter><Routes><Route path="*" element={<ScrutinyQueue/>}/></Routes></MemoryRouter>);

    expect(await screen.findByText('NEW-SUBMISSION')).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith('/fdrs',{params:{page:1,size:100}});
    expect(client.get).toHaveBeenCalledWith('/fdrs',{params:{page:2,size:100}});
  });

  it('renders conversational Command Center replies separately from action plans', async () => {
    client.get.mockResolvedValueOnce({ data: [] });
    client.post.mockResolvedValueOnce({ data: {
      mode: 'chat',
      reply: 'Hello! I can help with general FDR guidance.',
      interpreter: 'llm-chat',
    } });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Ask a question or describe an FDR task'), { target: { value: 'Hello' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(await screen.findByText(/Assistant: Hello! I can help with general FDR guidance./)).toBeInTheDocument();
    expect(screen.queryByText(/Execution plan · Tool:/)).not.toBeInTheDocument();
  });

  it('keeps prior results hidden and expands timestamp-ordered history on demand', async () => {
    client.get.mockResolvedValue({ data: Array.from({ length: 8 }, (_, index) => ({
      id: index + 1,
      raw_command: `Previous request ${index + 1}`,
      status: 'succeeded',
      result_summary: `Result ${index + 1}`,
      mode: 'action',
      created_at: new Date(Date.UTC(2026, 0, index + 1)).toISOString(),
    })).reverse() });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);

    expect(await screen.findByRole('button', { name: 'Show previous results (8)' })).toBeInTheDocument();
    expect(screen.queryByText('Previous request 8')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show previous results (8)' }));
    const newest = await screen.findByRole('button', { name: /Previous request 8/ });
    const oldest = screen.getByRole('button', { name: /Previous request 1/ });
    expect(newest).toBeInTheDocument();
    expect(oldest).toBeInTheDocument();
    expect(newest.compareDocumentPosition(oldest) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText(new Date(Date.UTC(2026, 0, 8)).toLocaleString())).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Hide previous results' })).toHaveAttribute('aria-expanded', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'Hide previous results' }));
    expect(screen.queryByRole('button', { name: /Previous request 1/ })).not.toBeInTheDocument();
  });

  it('shows completed-step progress and an active indicator without claiming a false zero percent', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/commands') return Promise.resolve({ data: [{
        id: 9,
        raw_command: 'Count records and list recent FDRs',
        status: 'running',
        mode: 'action',
        created_at: new Date(Date.UTC(2026, 0, 9)).toISOString(),
      }] });
      if (url === '/commands/9') return Promise.resolve({ data: {
        command_id: 9,
        status: 'running',
        queued: true,
        execution: { claimed_at: new Date(Date.now() - 60_000).toISOString() },
        steps: [
          { step: 1, task_id: 'count', tool: 'count_fdrs', status: 'succeeded',
            execution_steps: [
              { step: 1, label: 'Check authorization and prerequisites', status: 'succeeded' },
              { step: 2, label: 'Run count fdrs', status: 'succeeded' },
              { step: 3, label: 'Validate and persist result', status: 'succeeded' },
            ] },
          { step: 2, task_id: 'recent', tool: 'list_recent_fdrs', status: 'running',
            execution_steps: [
              { step: 1, label: 'Check authorization and prerequisites', status: 'succeeded' },
              { step: 2, label: 'Run list recent fdrs', status: 'running' },
              { step: 3, label: 'Validate and persist result', status: 'pending' },
            ] },
        ],
        current_step: 'Running step 2 of 2',
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);

    fireEvent.click(await screen.findByRole('button', { name: 'Show previous results (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: /Count records and list recent FDRs/ }));

    expect(await screen.findByText('67% completed · 1 of 2 tasks · 4 of 6 steps')).toBeInTheDocument();
    expect(screen.getByText(/Task 1: Count authorized FDR records/)).toBeInTheDocument();
    expect(screen.getAllByText('Check authorization and prerequisites')).toHaveLength(4);
    expect(screen.getByRole('progressbar', { name: 'Execution progress' })).toHaveAttribute('aria-valuenow', '67');
    expect(screen.queryByText('0% completed')).not.toBeInTheDocument();
    expect(screen.getByText(/^Est\..*left$/)).toBeInTheDocument();
  });

  it('shows an asynchronous FDR workflow as waiting rather than completed', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/commands') return Promise.resolve({ data: [{
        id: 72,
        raw_command: 'Recheck one FDR',
        status: 'running',
        mode: 'action',
      }] });
      if (url === '/commands/72') return Promise.resolve({ data: {
        id: 72,
        status: 'running',
        execution: { stage: 'waiting_workflows', claimed_at: new Date().toISOString() },
        workflow_references: [{ task_id: 'recheck', workflow_id: 901, status: 'running' }],
        steps: [{
          step: 1,
          task_id: 'recheck',
          tool: 'recheck_document',
          status: 'waiting',
          execution_steps: [
            { step: 1, label: 'Check authorization and prerequisites', status: 'succeeded' },
            { step: 2, label: 'Run recheck document', status: 'succeeded' },
            { step: 3, label: 'Validate and persist result', status: 'waiting' },
          ],
        }],
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);

    fireEvent.click(await screen.findByRole('button', { name: 'Show previous results (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: /Recheck one FDR/ }));

    expect(await screen.findByText(/Waiting for background workflows · command is still in progress/)).toBeInTheDocument();
    expect(screen.getByText('FDR workflow #901 · running')).toBeInTheDocument();
    expect(screen.getAllByText('Waiting for workflow')).toHaveLength(2);
    expect(screen.queryByText(/^Est\..*left$/)).not.toBeInTheDocument();
    expect(screen.queryByText('100% completed')).not.toBeInTheDocument();
  });

  it('does not show stale planned substeps after a legacy worker reports task completion or failure', async () => {
    const plannedPhases = [
      { step: 1, label: 'Check authorization and prerequisites', status: 'pending' },
      { step: 2, label: 'Run registered operation', status: 'pending' },
      { step: 3, label: 'Validate and persist result', status: 'pending' },
    ];
    client.get.mockImplementation((url) => {
      if (url === '/commands') return Promise.resolve({ data: [{
        id: 41, raw_command: 'Review and verify one recent FDR', status: 'partially_completed',
      }] });
      if (url === '/commands/41') return Promise.resolve({ data: {
        command_id: 41, status: 'partially_completed',
        interpreted_plan: { steps: [
          { step: 1, task_id: 'task-a', tool: 'list_recent_fdrs', execution_steps: plannedPhases },
          { step: 2, task_id: 'task-b', tool: 'recheck_document', execution_steps: plannedPhases },
        ] },
        steps: [
          { step: 1, task_id: 'task-a', tool: 'list_recent_fdrs', status: 'succeeded' },
          { step: 2, task_id: 'task-b', tool: 'recheck_document', status: 'failed',
            error: 'This operation could not be completed.' },
        ],
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Show previous results (1)' }));
    fireEvent.click(screen.getByRole('button', { name: /Review and verify one recent FDR/ }));

    expect(await screen.findByText('50% completed · 1 of 2 tasks · 1 of 2 steps')).toBeInTheDocument();
    expect(screen.getAllByText('Task result (detailed phase status unavailable)').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('This operation could not be completed.')).toBeInTheDocument();
    expect(screen.queryByText('Check authorization and prerequisites')).not.toBeInTheDocument();
  });

  it('disables a Command Center write confirmation once the command is queued', async () => {
    client.get.mockResolvedValue({ data: [] });
    client.post.mockImplementation((url) => url === '/commands/interpret'
      ? Promise.resolve({ data: {
        mode: 'action', command_id: 12, status: 'planned', plan_hash: 'plan-hash',
        requires_confirmation: true, queued: false,
        plan: [{ step: 1, tool: 'pause_case', resolved_targets: [{ fdr_id: 7, fdr_number: 'FDR-7' }],
          effect_summary: 'Pause FDR-7', requires_confirmation: true }],
      } })
      : Promise.resolve({ data: { command_id: 12, status: 'confirmed', queued: true } }));
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Ask a question or describe an FDR task'), {
      target: { value: 'Pause FDR-7' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm and execute' }));
    const queued = await screen.findByRole('button', { name: 'Command queued' });
    expect(queued).toBeDisabled();
    expect(client.post).toHaveBeenCalledTimes(2);
  });

  it('shows each registered action and its effects in a composed Command Center plan', async () => {
    client.get.mockResolvedValue({ data: [] });
    client.post.mockResolvedValueOnce({ data: {
      mode: 'action', command_id: 24, status: 'planned', plan_hash: 'multi-plan',
      interpreter: 'llm-structured-groq', requires_confirmation: true,
      plan: [
        { step: 1, tool: 'find_fdrs', resolved_targets: [{ fdr_id: 5, fdr_number: 'FDR-5',
          duplicate_reference: true, bank_name: 'SBI', amount: 1000, maturity_date: '2027-02-10' }],
          effect_summary: 'Find deposits maturing within 30 days.', requires_confirmation: false },
        { step: 2, tool: 'prepare_reminders', resolved_targets: [{ fdr_id: 5, fdr_number: 'FDR-5',
          duplicate_reference: true, bank_name: 'SBI', amount: 1000, maturity_date: '2027-02-10' }],
          effect_summary: 'Prepare reminder drafts; no messages are sent.', requires_confirmation: true },
      ],
    } });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Ask a question or describe an FDR task'), {
      target: { value: 'Find deposits maturing soon and prepare reminders' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(await screen.findAllByText(/Task 1: Find FDRs matching the maturity criteria/)).toHaveLength(2);
    expect(screen.getAllByText(/Task 2: Prepare reminder drafts/)).toHaveLength(2);
    expect(screen.queryByText(/Plan source:/)).not.toBeInTheDocument();
    expect(screen.getByText('Prepare reminder drafts; no messages are sent.')).toBeInTheDocument();
    expect(screen.getAllByText(/record #5/)).toHaveLength(1);
    expect(screen.getByText(/duplicate FDR number; distinguish by record #/)).toBeInTheDocument();
  });

  it('renders grounded FDR answers without exposing internal provider details or raw JSON', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/commands') return Promise.resolve({ data: [{
        id: 8, raw_command: 'What is recorded for FDR-1024?', status: 'succeeded',
      }] });
      if (url === '/commands/8') return Promise.resolve({ data: {
        command_id: 8, status: 'succeeded', result_summary: 'Recorded amount is 1000.',
        steps: [{ tool: 'get_fdr_details', result: {
          answer: 'FDR-1024 has a recorded amount of 1000.',
          answer_source: 'llm-grounded',
          data: { fdr: { fdr_number: 'FDR-1024', amount: 1000 } },
        } }],
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Show previous results (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: /What is recorded for FDR-1024/ }));
    expect(await screen.findByText('FDR-1024 has a recorded amount of 1000.')).toBeInTheDocument();
    expect(screen.queryByText(/LLM answer grounded/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Show structured database result/)).not.toBeInTheDocument();
    expect(screen.queryByText(/"fdr_number"/)).not.toBeInTheDocument();
  });

  it('renders all successful task answers instead of hiding later steps', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/commands') return Promise.resolve({ data: [{
        id: 15, raw_command: 'Count records and list recent FDRs', status: 'succeeded',
      }] });
      if (url === '/commands/15') return Promise.resolve({ data: {
        command_id: 15, status: 'succeeded',
        result_summary: 'Step 1 count result.\\nStep 2 recent result.',
        steps: [
          { step: 1, task_id: 'count', tool: 'count_fdrs', status: 'succeeded',
            result: { answer: 'There are 12 FDR records.' } },
          { step: 2, task_id: 'recent', tool: 'list_recent_fdrs', status: 'succeeded',
            result: { answer: 'Here are the 2 most recently created FDR records.' } },
        ],
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Show previous results (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: /Count records and list recent FDRs/ }));

    expect(await screen.findByText('There are 12 FDR records.')).toBeInTheDocument();
    expect(screen.getByText('Here are the 2 most recently created FDR records.')).toBeInTheDocument();
  });

  it('renders actual structured FDR rows and honors grouping returned by the tool', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/commands') return Promise.resolve({ data: [{
        id: 19, raw_command: 'Find maturing FDRs grouped by institution', status: 'succeeded',
      }] });
      if (url === '/commands/19') return Promise.resolve({ data: {
        command_id: 19, status: 'succeeded',
        result_summary: 'Found one maturing FDR.',
        steps: [{
          step: 1, task_id: 'maturing', tool: 'find_fdrs', status: 'succeeded',
          result: {
            answer: 'Found one maturing FDR.',
            data: {
              found: 1, truncated: false,
              grouped_by_institution: [{
                institution: 'Actual College',
                count: 1,
                records: [{
                  fdr_id: 73, fdr_number: 'FDR-REAL-73', bank_name: 'SBI',
                  amount: 25000, maturity_date: '2027-02-01',
                }],
              }],
            },
          },
        }],
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Show previous results (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: /Find maturing FDRs grouped by institution/ }));

    expect(await screen.findByText(/Tool records · showing 1 of 1/)).toBeInTheDocument();
    expect(screen.getByText(/Actual College · 1/)).toBeInTheDocument();
    expect(screen.getByText('FDR-REAL-73').closest('li')).toHaveTextContent('Actual College');
  });

  it('accepts a supported upload and reports the selected file', () => {
    render(<FileDropzone required/>);
    fireEvent.change(screen.getByLabelText(/Choose a PDF or image scan/), { target: { files: [new File(['%PDF-1.4'], 'receipt.pdf', { type: 'application/pdf' })] } });
    expect(screen.getByText('receipt.pdf')).toBeInTheDocument();
  });

  it('requires review confirmation for every extracted field before FDR submission', async () => {
    client.post.mockResolvedValueOnce({data:{fields:{fdr_number:'FDR-123',bank_name:'SBI',branch:null,amount:'1000',issue_date:'2025-01-01',maturity_date:'2030-01-01',holder:'College'},confidence:{fdr_number:.9,bank_name:.9,branch:0,amount:.9,issue_date:.9,maturity_date:.9,holder:.9},format_check:{status:'fdr_like',reason:'FDR-like layout detected.'}}});
    const onSubmit=vi.fn();
    render(<FdrUploadForm onSubmit={onSubmit}/>);
    fireEvent.change(screen.getByLabelText(/FDR scan/),{target:{files:[new File(['%PDF-1.4'],'fdr.pdf',{type:'application/pdf'})]}});
    fireEvent.click(screen.getByRole('button',{name:'Extract and prefill fields'}));
    await screen.findByDisplayValue('FDR-123');
    expect(screen.getByText(/Generic FDR format screen: fdr like/i)).toBeInTheDocument();
    expect(screen.getByText(/does not verify that the deposit exists/i)).toBeInTheDocument();
    const submit=screen.getByRole('button',{name:'Submit confirmed FDR'});
    expect(submit).toBeDisabled();
    expect(onSubmit).not.toHaveBeenCalled();
    screen.getAllByRole('checkbox').forEach(box=>fireEvent.click(box));
    expect(submit).toBeEnabled();
    fireEvent.submit(submit.closest('form'));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0].get('confirmed_fields')).toContain('maturity_date');
    expect(JSON.parse(onSubmit.mock.calls[0][0].get('field_provenance')).branch).toBe('DECLARED');
  });

  it('explains when OCR completes without recognizing any fields', async () => {
    client.post.mockResolvedValueOnce({data:{
      fields:{fdr_number:null,bank_name:null,branch:null,amount:null,issue_date:null,maturity_date:null,holder:null},
      confidence:{fdr_number:0,bank_name:0,branch:0,amount:0,issue_date:0,maturity_date:0,holder:0},
    }});
    render(<FdrUploadForm/>);
    fireEvent.change(screen.getByLabelText(/FDR scan/),{target:{files:[new File(['scan'],'scan.png',{type:'image/png'})]}});
    fireEvent.click(screen.getByRole('button',{name:'Extract and prefill fields'}));
    expect(await screen.findByText(/OCR returned no readable fields/)).toBeInTheDocument();
  });

  it('requires a reason before making a refund decision', () => {
    const onDecide = vi.fn();
    render(<RefundDecisionPanel refund={{id:3}} onDecide={onDecide}/>);
    expect(screen.getByRole('button', {name:'Approve release'})).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Decision remarks'), {target:{value:'Documents reviewed'}});
    fireEvent.click(screen.getByRole('button', {name:'Approve release'}));
    expect(onDecide).toHaveBeenCalledWith(3,'approved','Documents reviewed');
  });

  it('renders declared, OCR and bank comparison and marks a mismatch', () => {
    render(<SplitViewer fdr={{fdr_number:'FDR-12',declared_data:{amount:100}}} report={{ocr:{amount:100,document_format:'fdr_like',format_reason:'FDR structure detected.'},bank:{found:false,verification_status:'unsupported_bank',verification_message:'The demo gateway does not support ICICI Bank.'},discrepancies:[{field:'amount'}]}}/>);
    expect(screen.getAllByText(/Institution-declared/).length).toBeGreaterThan(0);
    expect(screen.getByText(/do not independently certify that an FDR is genuine/i)).toBeInTheDocument();
    expect(screen.getByText(/Generic FDR format screen: fdr like/i)).toBeInTheDocument();
    expect(screen.getByText(/does not support ICICI Bank/)).toBeInTheDocument();
    expect(screen.getByRole('row', { name: /Amount/ })).toHaveClass('bg-red-50');
  });

  it('labels unavailable OCR and bank values instead of leaving evidence cells blank', () => {
    render(<SplitViewer fdr={{fdr_number:'FDR-AXIS',declared_data:{fdr_number:'AXISFD-123'}}} report={{
      ocr:{confidence:0,document_format:'not_checked'},
      bank:{found:false,verification_status:'unsupported_bank'},
      discrepancies:[],
    }}/>);
    expect(screen.getAllByText('OCR unavailable')).toHaveLength(6);
    expect(screen.getAllByText('Not checked (not in demo gateway)')).toHaveLength(6);
    expect(screen.getByRole('row',{name:/FDR number AXISFD-123 OCR unavailable Not checked \(not in demo gateway\)/})).toBeInTheDocument();
  });

  it('explains if OCR is pending, failed, or completed without readable fields', () => {
    const fdr={fdr_number:'FDR-AXIS',declared_data:{}};
    const report={ocr:{confidence:0,document_format:'not_checked'},bank:null,discrepancies:[]};
    const pendingReport={...report,processing:{execution_state:'running',extraction_status:'running'}};
    const {rerender}=render(<SplitViewer fdr={fdr} report={pendingReport}/>);
    expect(screen.getByText(/Verification is queued or running/)).toBeInTheDocument();

    const failedReport={...report,processing:{
      execution_state:'failed',extraction_status:'failed',extraction_error_code:'TransientFailure',
    }};
    rerender(<SplitViewer fdr={fdr} report={failedReport}/>);
    expect(screen.getByText(/Check that the OCR provider and worker are running/)).toBeInTheDocument();

    const unreadableReport={...report,processing:{
      execution_state:'waiting_event',extraction_status:'succeeded',extraction_confidence:0,
    }};
    rerender(<SplitViewer fdr={fdr} report={unreadableReport}/>);
    expect(screen.getByText(/OCR completed but could not read any fields/)).toBeInTheDocument();
  });

  it('shows a missing scrutiny scan and allows a manual check', async () => {
    let documentAttempts = 0;
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'ICICI Bank', branch: 'Main',
        status: 'submitted', trust_badge: 'self_declared', declared_data: {},
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: {
        ocr: { document_format: 'fdr_like' }, bank: {}, discrepancies: [],
      } });
      if (url === '/fdrs/15/presigned-url') {
        documentAttempts += 1;
        if (documentAttempts === 1) return Promise.reject({ response: { status: 404, data: { detail: 'Document not found' } } });
        return Promise.resolve({ data: { url: 'https://storage.test/fdr-15.pdf' } });
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/official/review/15']}>
        <Routes><Route path="/official/review/:id" element={<ScrutinySplitView/>}/></Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText('No scan is attached to this FDR.')).toBeInTheDocument();
    expect(documentAttempts).toBe(1);
    fireEvent.click(screen.getByRole('button', { name: 'Check document again' }));
    expect(await screen.findByTitle('FDR scan')).toHaveAttribute('src', 'https://storage.test/fdr-15.pdf');
    expect(documentAttempts).toBe(2);
  });

  it('lets an official retry OCR against the stored scan', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'AXIS BANK', branch: 'Main',
        status: 'submitted', execution_state: 'completed', trust_badge: 'self_declared',
        declared_data: {},
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: {
        ocr: { confidence: 0, document_format: 'not_checked' }, bank: null, discrepancies: [],
      } });
      if (url === '/fdrs/15/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-15.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    client.post.mockResolvedValueOnce({ data: { queued: true, workflow_id: 21, execution_version: 2 } });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/official/review/15']}>
        <Routes><Route path="/official/review/:id" element={<ScrutinySplitView/>}/></Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Scan document & check bank' }));
    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      '/verification/15/run',
      null,
      expect.objectContaining({
        params: { reason: 'Official requested OCR and bank gateway retry from scrutiny review.' },
        headers: expect.objectContaining({ 'Idempotency-Key': expect.stringMatching(/^scrutiny-retry-15-/) }),
      }),
    ));
    expect(screen.getByRole('button', { name: 'Scan document & check bank' })).toBeInTheDocument();
  });

  it('keeps scan action available after OCR has already completed', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/16') return Promise.resolve({ data: {
        id: 16, fdr_number: 'FDR-16', bank_name: 'SBI', branch: 'Main',
        status: 'verified', execution_state: 'completed', trust_badge: 'mock_verified',
        declared_data: {},
      } });
      if (url === '/verification/16/report') return Promise.resolve({ data: {
        ocr: { confidence: 0.9, document_format: 'fdr_like' },
        bank: { found: true }, discrepancies: [],
        processing: { execution_state: 'completed', extraction_status: 'succeeded',
          extraction_completed_at: '2026-10-28T01:00:00Z' },
      } });
      if (url === '/fdrs/16/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-16.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    client.post.mockResolvedValueOnce({ data: { queued: true, workflow_id: 22, execution_version: 2 } });
    renderWithQueryClient(
      <MemoryRouter initialEntries={['/official/review/16']}>
        <Routes><Route path="/official/review/:id" element={<ScrutinySplitView/>}/></Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText(/Last OCR completed/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Scan again' }));
    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      '/verification/16/run',
      null,
      expect.objectContaining({
        params: { reason: 'Official requested OCR and bank gateway retry from scrutiny review.' },
      }),
    ));
  });

  it('automatically finds a scan uploaded after the scrutiny page was opened', async () => {
    vi.useFakeTimers();
    let documentAttempts = 0;
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'ICICI Bank', branch: 'Main',
        status: 'submitted', trust_badge: 'self_declared', declared_data: {},
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: {
        ocr: { document_format: 'fdr_like' }, bank: {}, discrepancies: [],
      } });
      if (url === '/fdrs/15/presigned-url') {
        documentAttempts += 1;
        if (documentAttempts === 1) return Promise.reject({ response: { status: 404, data: { detail: 'Document not found' } } });
        return Promise.resolve({ data: { url: 'https://storage.test/uploaded-fdr-15.pdf' } });
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    try {
      renderWithQueryClient(
        <MemoryRouter initialEntries={['/official/review/15']}>
          <Routes><Route path="/official/review/:id" element={<ScrutinySplitView/>}/></Routes>
        </MemoryRouter>,
      );
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(documentAttempts).toBe(1);
      expect(screen.getByText('No scan is attached to this FDR.')).toBeInTheDocument();

      await act(async () => { await vi.advanceTimersByTimeAsync(10000); });

      expect(documentAttempts).toBe(2);
      expect(screen.getByTitle('FDR scan')).toHaveAttribute('src', 'https://storage.test/uploaded-fdr-15.pdf');
    } finally {
      vi.useRealTimers();
    }
  });

  it('refreshes scrutiny evidence after an OCR retry completes', async () => {
    vi.useFakeTimers();
    let reportAttempts = 0;
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'SBI', branch: 'Main',
        status: 'submitted', trust_badge: 'self_declared', declared_data: {
          fdr_number: 'SBIFD20240123456',
        },
      } });
      if (url === '/verification/15/report') {
        reportAttempts += 1;
        return Promise.resolve({ data: {
          ocr: reportAttempts === 1
            ? { confidence: 0, document_format: 'not_checked' }
            : { confidence: 0.8, fdr_number: 'SBIFD20240123456', document_format: 'fdr_like' },
          bank: null,
          discrepancies: [],
        } });
      }
      if (url === '/fdrs/15/presigned-url') return Promise.resolve({ data: {
        url: 'https://storage.test/fdr-15.pdf',
      } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    try {
      renderWithQueryClient(
        <MemoryRouter initialEntries={['/official/review/15']}>
          <Routes><Route path="/official/review/:id" element={<ScrutinySplitView/>}/></Routes>
        </MemoryRouter>,
      );
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(reportAttempts).toBe(1);
      expect(screen.getAllByText(/Retry verification with the scan currently on file/).length).toBeGreaterThan(0);

      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });

      expect(reportAttempts).toBe(2);
      expect(screen.getByText('Generic FDR format screen: fdr like.')).toBeInTheDocument();
      expect(screen.getByRole('row', { name: /FDR number SBIFD20240123456 SBIFD20240123456/ })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('lets an institution attach a missing scan to the existing FDR and refresh its preview', async () => {
    let scanUploaded = false;
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'ICICI Bank', amount: 500000,
        issue_date: '2024-01-15', maturity_date: '2026-01-15', status: 'submitted',
        lifecycle_state: 'submitted', execution_state: 'waiting_human',
        declared_data: {}, is_synthetic: false,
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: { discrepancies: [], ocr: {}, bank: {} } });
      if (url === '/institution/ml/recommendations') return Promise.resolve({ data: { recommendations: [] } });
      if (url === '/workflows') return Promise.resolve({ data: [] });
      if (url === '/fdrs/15/presigned-url') return scanUploaded
        ? Promise.resolve({ data: { url: 'https://storage.test/saved-fdr-15.pdf' } })
        : Promise.reject({ response: { status: 404, data: { detail: 'Document not found' } } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    client.post.mockImplementationOnce(() => {
      scanUploaded = true;
      return Promise.resolve({ data: { id: 21, fdr_id: 15, doc_type: 'fdr_scan' } });
    });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/institution/fdrs/15']}>
        <Routes><Route path="/institution/fdrs/:id" element={<InstitutionFdrDetail/>}/></Routes>
      </MemoryRouter>,
    );

    const scanInput = await screen.findByLabelText('Attach receipt scan');
    fireEvent.change(scanInput, { target: { files: [new File(['%PDF-1.4'], 'receipt.pdf', { type: 'application/pdf' })] } });

    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      '/documents/15?doc_type=fdr_scan',
      expect.any(FormData),
    ));
    expect(await screen.findByTitle('FDR scan for FDR-15')).toHaveAttribute('src', 'https://storage.test/saved-fdr-15.pdf');
  });

  it('lets an institution replace a scan when OCR evidence is missing and retries verification', async () => {
    let retried = false;
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'SBI', amount: 500000,
        issue_date: '2024-01-15', maturity_date: '2026-01-15', status: 'submitted',
        lifecycle_state: 'submitted', execution_state: 'completed',
        declared_data: {}, is_synthetic: false,
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: retried
        ? { ocr: { confidence: 1, document_format: 'fdr_like' }, bank: {}, discrepancies: [] }
        : { ocr: { confidence: 0, document_format: 'not_checked' }, bank: {}, discrepancies: [] } });
      if (url === '/institution/ml/recommendations') return Promise.resolve({ data: { recommendations: [] } });
      if (url === '/workflows') return Promise.resolve({ data: [] });
      if (url === '/fdrs/15/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-15.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    client.post.mockImplementationOnce(() => {
      retried = true;
      return Promise.resolve({ data: { id: 22, fdr_id: 15, doc_type: 'fdr_scan' } });
    });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/institution/fdrs/15']}>
        <Routes><Route path="/institution/fdrs/:id" element={<InstitutionFdrDetail/>}/></Routes>
      </MemoryRouter>,
    );

    const scanInput = await screen.findByLabelText('Replace scan and retry extraction');
    fireEvent.change(scanInput, { target: { files: [new File(['%PDF-1.4'], 'receipt.pdf', { type: 'application/pdf' })] } });

    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      '/documents/15?doc_type=fdr_scan',
      expect.any(FormData),
    ));
    await waitFor(() => expect(screen.queryByLabelText('Replace scan and retry extraction')).not.toBeInTheDocument());
  });

  it('does not ask an institution to re-upload after successful OCR.space extraction without format assessment', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'FDR-15', bank_name: 'SBI', amount: 500000,
        issue_date: '2024-01-15', maturity_date: '2026-01-15', status: 'submitted',
        lifecycle_state: 'submitted', execution_state: 'completed',
        declared_data: {}, is_synthetic: false,
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: {
        ocr: { confidence: 0.75, document_format: 'not_checked' }, bank: {}, discrepancies: [],
      } });
      if (url === '/institution/ml/recommendations') return Promise.resolve({ data: { recommendations: [] } });
      if (url === '/workflows') return Promise.resolve({ data: [] });
      if (url === '/fdrs/15/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-15.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/institution/fdrs/15']}>
        <Routes><Route path="/institution/fdrs/:id" element={<InstitutionFdrDetail/>}/></Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByTitle('FDR scan for FDR-15')).toBeInTheDocument();
    expect(screen.queryByLabelText('Replace scan and retry extraction')).not.toBeInTheDocument();
  });

  it('logs in and routes an institution to its portal', async () => {
    client.post.mockResolvedValue({data:{mfa_required:false,user:{id:1,email:'school@example.test',role:'institution',institution_id:1}}});
    render(<MemoryRouter initialEntries={['/login?portal=institution']}><Routes><Route path="/login" element={<Login/>}/><Route path="/institution" element={<p>Institution portal ready</p>}/></Routes></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Email address'), {target:{value:'school@example.test'}});
    fireEvent.change(screen.getByLabelText('Password'), {target:{value:'DemoPass123!'}});
    fireEvent.click(screen.getByRole('button', {name:'Secure access'}));
    await waitFor(() => expect(screen.getByText('Institution portal ready')).toBeInTheDocument());
    expect(client.post).toHaveBeenCalledWith('/auth/login',{
      email:'school@example.test',password:'DemoPass123!',portal:'institution',
    });
  });

  it('reports a backend connection error separately from invalid credentials', async () => {
    client.post.mockRejectedValueOnce(new Error('Network Error'));
    render(<MemoryRouter initialEntries={['/login?portal=institution']}><Routes><Route path="/login" element={<Login/>}/></Routes></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Email address'), {target:{value:'school@example.test'}});
    fireEvent.change(screen.getByLabelText('Password'), {target:{value:'DemoPass123!'}});
    fireEvent.click(screen.getByRole('button', {name:'Secure access'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the login service');
  });

  it('shows and retries discrepancy API errors instead of showing an empty board', async () => {
    client.get.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ data: [] });
    renderWithQueryClient(<DiscrepancyBoard />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load discrepancies');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('No open discrepancies')).toBeInTheDocument();
  });

  it('shows and retries institution list API errors instead of showing an empty list', async () => {
    client.get.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ data: [] });
    renderWithQueryClient(<InstitutionsList />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load institutions');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('No institutions found')).toBeInTheDocument();
  });

  it('exposes admin delivery monitoring and command center in navigation', () => {
    useAuthStore.getState().setUser({ role: 'admin' });
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    expect(screen.getByRole('link', { name: 'Delivery monitor' })).toHaveAttribute('href', '/admin/notifications');
    expect(screen.getByRole('link', { name: 'Command Center' })).toHaveAttribute('href', '/admin/command');
  });

  it('exposes the scoped Command Center in institution navigation', () => {
    useAuthStore.getState().setUser({ role: 'institution' });
    render(<MemoryRouter><Sidebar /></MemoryRouter>);
    expect(screen.getAllByRole('link', { name: 'Command Center' }).map(link => link.getAttribute('href')))
      .toEqual(['/institution/command', '/institution/command']);
  });

  it('surfaces FDR-list errors and disables test-alert submission', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/admin/notification-deliveries') return Promise.resolve({ data: [] });
      if (url === '/fdrs') return Promise.reject(new Error('offline'));
      return Promise.reject(new Error(`Unexpected request: ${url}`));
    });
    renderWithQueryClient(<AdminAlerts />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load FDRs for a test alert');
    expect(screen.getByRole('button', { name: 'Queue test alert' })).toBeDisabled();
  });

  it('clears institution assignment when an institution user becomes staff', async () => {
    client.get.mockResolvedValueOnce({ data: [{
      id: 2, email: 'school@example.test', full_name: 'School User',
      role: 'institution', institution_id: 9, status: 'active',
    }] });
    client.patch.mockResolvedValueOnce({ data: {} });
    vi.spyOn(window, 'confirm').mockReturnValueOnce(true);
    renderWithQueryClient(<MemoryRouter><AdminRoles /></MemoryRouter>);
    const role = await screen.findByRole('combobox', { name: 'Role for school@example.test' });
    fireEvent.change(role, { target: { value: 'aicte_official' } });
    await waitFor(() => expect(client.patch).toHaveBeenCalledWith('/admin/users/2', {
      role: 'aicte_official', institution_id: null,
    }));
  });

  it('asks for an institution ID when assigning an institution role from user accounts', async () => {
    client.get.mockResolvedValueOnce({ data: [{
      id: 3, email: 'staff@example.test', full_name: 'Staff User',
      role: 'aicte_official', institution_id: null, status: 'active',
    }] });
    client.patch.mockResolvedValueOnce({ data: {} });
    vi.spyOn(window, 'prompt')
      .mockReturnValueOnce('institution')
      .mockReturnValueOnce('42');
    vi.spyOn(window, 'confirm').mockReturnValueOnce(true);
    renderWithQueryClient(<AdminAccounts />);
    fireEvent.click(await screen.findByRole('button', { name: 'Change role' }));
    await waitFor(() => expect(client.patch).toHaveBeenCalledWith('/admin/users/3', {
      role: 'institution', institution_id: 42,
    }));
  });

  it('toggles password visibility accessibly and prevents repeated submission while pending', async () => {
    let finish;
    client.post.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    render(<MemoryRouter initialEntries={['/login?portal=admin']}><Routes><Route path="/login" element={<Login/>}/><Route path="/admin" element={<p>Super Admin ready</p>}/></Routes></MemoryRouter>);
    const password = screen.getByLabelText('Password');
    expect(password).toHaveAttribute('type','password');
    fireEvent.click(screen.getByRole('button',{name:'Show password'}));
    expect(password).toHaveAttribute('type','text');
    fireEvent.click(screen.getByRole('button',{name:'Hide password'}));
    expect(password).toHaveAttribute('type','password');
    fireEvent.change(screen.getByLabelText('Email address'),{target:{value:'root@example.test'}});
    fireEvent.change(password,{target:{value:'not-rendered-in-dom'}});
    fireEvent.click(screen.getByRole('button',{name:'Secure access'}));
    expect(screen.getByRole('button',{name:'Signing in…'})).toBeDisabled();
    expect(client.post).toHaveBeenCalledTimes(1);
    finish({data:{mfa_required:false,user:{id:2,email:'root@example.test',role:'admin'}}});
    await screen.findByText('Super Admin ready');
  });

  it.each([
    ['Institution registration', InstitutionRegister],
    ['AICTE Official application', OfficialRegister],
  ])('lets users reveal and hide their password on %s', (title, RegistrationPage) => {
    render(<MemoryRouter><RegistrationPage/></MemoryRouter>);
    const password = screen.getByLabelText(/Password/);
    expect(password).toHaveAttribute('type', 'password');
    fireEvent.change(password, {target: {value: 'VisibleOnlyOnRequest123!'}});
    fireEvent.click(screen.getByRole('button', {name: 'Show password'}));
    expect(password).toHaveAttribute('type', 'text');
    expect(password).toHaveValue('VisibleOnlyOnRequest123!');
    fireEvent.click(screen.getByRole('button', {name: 'Hide password'}));
    expect(password).toHaveAttribute('type', 'password');
  });

  it('blocks cross-role redirect targets after successful authentication', async () => {
    client.post.mockResolvedValueOnce({data:{mfa_required:false,user:{id:1,email:'college@example.test',role:'institution',institution_id:1}}});
    render(<MemoryRouter initialEntries={[{pathname:'/login',search:'?portal=institution',state:{from:{pathname:'/admin'}}}]}><Routes><Route path="/login" element={<Login/>}/><Route path="/institution" element={<p>Institution portal ready</p>}/><Route path="/admin" element={<p>Super Admin private</p>}/></Routes></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Email address'),{target:{value:'college@example.test'}});
    fireEvent.change(screen.getByLabelText('Password'),{target:{value:'Safe-Password-2026'}});
    fireEvent.click(screen.getByRole('button',{name:'Secure access'}));
    await screen.findByText('Institution portal ready');
    expect(screen.queryByText('Super Admin private')).not.toBeInTheDocument();
  });

  it('submits the setup secret only with the initial Super Admin setup request', async () => {
    client.post.mockResolvedValueOnce({data:{message:'Initial Super Admin account created. You can now sign in.'}});
    render(<MemoryRouter><SuperAdminSetup/></MemoryRouter>);
    fireEvent.change(screen.getByLabelText('Full name'),{target:{value:'Initial Portal Owner'}});
    fireEvent.change(screen.getByLabelText('Official email'),{target:{value:'root@example.test'}});
    fireEvent.change(screen.getByLabelText('Phone number'),{target:{value:'+1 202 555 0164'}});
    fireEvent.change(screen.getByLabelText('Password'),{target:{value:'Complex-Initial-Passphrase-2026!'}});
    fireEvent.change(screen.getByLabelText('Confirm password'),{target:{value:'Complex-Initial-Passphrase-2026!'}});
    fireEvent.change(screen.getByLabelText('Super Admin setup secret'),{target:{value:'private-one-time-secret'}});
    fireEvent.click(screen.getByRole('button',{name:'Create initial Super Admin'}));
    await screen.findByText(/Initial Super Admin created/);
    expect(client.post).toHaveBeenCalledWith('/auth/register/super-admin',expect.objectContaining({
      setup_secret:'private-one-time-secret',email:'root@example.test',phone_number:'+1 202 555 0164',
    }));
  });

  it('offers three centralized portal choices and groups each allowed signup beside its role', async () => {
    render(<MemoryRouter initialEntries={['/login']}><Routes><Route path="/login" element={<Login/>}/></Routes></MemoryRouter>);
    expect(screen.getByRole('heading',{name:'Select your role'})).toBeInTheDocument();
    const cases = [
      ['Institutional User','Register institution','/institution/register'],
      ['AICTE Official','Apply as AICTE Official','/official/register'],
      ['Super Admin','First-time setup only','/super-admin/setup'],
    ];
    for (const [portal, linkName, href] of cases) {
      fireEvent.click(screen.getByRole('button',{name:portal}));
      await waitFor(() => expect(screen.getByRole('link',{name:linkName})).toHaveAttribute('href',href));
    }
  });

  it.each(['/institution/login','/official/login','/admin/login'])('%s routes to the one shared login screen', async path => {
    useAuthStore.getState().clearSession();
    render(<MemoryRouter initialEntries={[path]}><AppRoutes/></MemoryRouter>);
    expect(await screen.findByRole('heading',{name:'Sign in to NidhiTrack'})).toBeInTheDocument();
  });

  it.each(['/official/register','/super-admin/setup'])('%s renders outside dashboard chrome', path => {
    render(<MemoryRouter initialEntries={[path]}><Layout><p>Standalone public form</p></Layout></MemoryRouter>);
    expect(screen.getByText('Standalone public form')).toBeInTheDocument();
    expect(screen.queryByRole('navigation',{name:'Main navigation'})).not.toBeInTheDocument();
  });

  it('redirects direct protected-dashboard access to the shared role-choice login', async () => {
    useAuthStore.getState().clearSession();
    render(<MemoryRouter initialEntries={['/admin']}><Layout><AppRoutes/></Layout></MemoryRouter>);
    expect(await screen.findByRole('heading',{name:'Sign in to NidhiTrack'})).toBeInTheDocument();
    expect(screen.queryByRole('navigation',{name:'Main navigation'})).not.toBeInTheDocument();
  });

  it('uses server-side control-room counts and loads workflows with a stable cursor', async () => {
    const first=Array.from({length:100},(_,i)=>({id:i+1,fdr_id:i+1,is_synthetic:false,
      lifecycle_state:'submitted',execution_state:'running',authorization_state:'pending',
      current_node:'extract_document',updated_at:'2026-10-27T12:00:00Z'}));
    const second=[{id:101,fdr_id:999,is_synthetic:false,lifecycle_state:'submitted',
      execution_state:'blocked',authorization_state:'pending',current_node:'validate_fields',
      updated_at:'2026-10-27T12:00:00Z'}];
    client.get.mockImplementation((url,config)=>{
      if(url==='/workflows/control-room/summary')return Promise.resolve({data:{
        total_workflows:101,total_fdrs:102,fdrs_without_workflow:1,
        execution_state_counts:{running:100,blocked:1,failed:0,waiting_human:0,paused:0},
      }});
      if(url==='/workflows/control-room')return Promise.resolve({data:config.params.before_id
        ?{items:second,has_more:false,next_before_id:null}
        :{items:first,has_more:true,next_before_id:1}});
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    renderWithQueryClient(<MemoryRouter><WorkflowControlRoom/></MemoryRouter>);
    expect(await screen.findByText('100')).toBeInTheDocument();
    expect(screen.getByText(/1 FDR record\(s\) have no workflow instance/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button',{name:'Load more workflows'}));
    expect(await screen.findByText('FDR #999')).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith('/workflows/control-room',{params:{page_size:100}});
    expect(client.get).toHaveBeenCalledWith('/workflows/control-room',{params:{page_size:100,before_id:1}});
  });

  it('restores the authenticated role after a protected-page reload using the backend session', async () => {
    useAuthStore.setState({user:null,status:'loading'});
    client.get.mockImplementation(url=>url==='/auth/csrf'
      ? Promise.resolve({data:{csrf_token:'bootstrap-csrf'}})
      : url==='/auth/me'
        ? Promise.resolve({data:{id:14,role:'aicte_official',must_change_password:false}})
        : Promise.reject(new Error(`Unexpected GET ${url}`)));
    render(<MemoryRouter initialEntries={['/account/change-password']}><App/></MemoryRouter>);
    expect(await screen.findByRole('heading',{name:'Change password'})).toBeInTheDocument();
    expect(client.get.mock.calls.slice(-2)).toEqual([['/auth/csrf'],['/auth/me']]);
    expect(useAuthStore.getState().status).toBe('authenticated');
  });

  it('keeps session restoration pending instead of clearing auth state on a temporary API outage', async () => {
    useAuthStore.setState({user:null,status:'loading'});
    client.get.mockRejectedValueOnce(new Error('temporary network failure'));
    render(<MemoryRouter initialEntries={['/account/change-password']}><App/></MemoryRouter>);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not verify your session');
    expect(useAuthStore.getState().status).toBe('unavailable');
  });

  it('routes a selected role from the three-choice login to the same shared login form', async () => {
    render(<MemoryRouter initialEntries={['/login']}><Routes><Route path="/login" element={<Login/>}/></Routes></MemoryRouter>);
    fireEvent.click(screen.getByRole('button',{name:'AICTE Official'}));
    expect(await screen.findByRole('heading',{name:'Sign in to NidhiTrack'})).toBeInTheDocument();
    expect(screen.getByText('AICTE Official')).toBeInTheDocument();
  });
});
