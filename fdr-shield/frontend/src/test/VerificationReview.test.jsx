import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { client } from '../api/client';
import DiscrepancyList from '../components/fdr/DiscrepancyList';
import SplitViewer from '../components/fdr/SplitViewer';
import ScrutinySplitView from '../pages/bureau/ScrutinySplitView';

vi.mock('../api/client', () => ({ client: { post: vi.fn(), get: vi.fn(), patch: vi.fn() } }));

function renderWithQueryClient(ui) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Official verification review fixes', () => {
  it('separates open findings from resolved history and uses plain labels without legacy wording', () => {
    render(
      <DiscrepancyList
        onResolve={vi.fn()}
        items={[
          {
            id: 1, field: 'fdr_number', declared_value: 'SBIFD1', extracted_value: '2024FD1',
            source: 'validation_rule', severity: 'high', resolved: false,
            rule_id: 'declared_extracted_fdr_number_match',
          },
          {
            id: 2, field: 'fdr_number', declared_value: 'SBIFD1', extracted_value: '42',
            source: 'validation_rule', severity: 'high', resolved: false,
            rule_id: 'duplicate_instrument_reference',
          },
          {
            id: 3, field: 'holder', declared_value: 'Holder Name', extracted_value: '',
            source: 'validation_rule', severity: 'low', resolved: true,
            rule_id: 'extraction_missing_field',
          },
        ]}
      />,
    );

    expect(screen.getAllByText('FDR number').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Checked by: Validation rule').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('High priority')).toBeInTheDocument();
    expect(screen.getByText('Registry warning')).toBeInTheDocument();
    expect(screen.getByText(/Registry duplicate check only/)).toBeInTheDocument();
    expect(screen.queryByText(/does not mean/)).not.toBeInTheDocument();
    expect(screen.queryByText(/“31”|"31"/)).not.toBeInTheDocument();
    expect(screen.getByText('Resolved history (1)')).toBeInTheDocument();
    expect(screen.getByText('Resolved')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Resolve discrepancy' })).toHaveLength(2);
  });

  it('does not highlight evidence rows for resolved findings and does not claim a format check ran', () => {
    render(
      <SplitViewer
        fdr={{ fdr_number: 'SBIFD1', declared_data: { amount: 100 } }}
        report={{
          ocr: {
            amount: 100, confidence: 0.5, document_format: 'not_checked',
            format_reason: 'OCR.space performs text extraction only; no document-format assessment was run.',
          },
          bank: { found: false, verification_status: 'gateway_unavailable' },
          discrepancies: [{ field: 'amount', resolved: true, severity: 'high', source: 'ocr' }],
        }}
      />,
    );

    expect(screen.getByRole('row', { name: /Amount/ })).not.toHaveClass('bg-red-50');
    expect(screen.getByText(/Text extraction does not verify the document format or authenticity/)).toBeInTheDocument();
    expect(screen.queryByText(/This checks document appearance only/)).not.toBeInTheDocument();
    expect(screen.getByText(/field coverage 50%/)).toBeInTheDocument();
  });

  it('requires a reviewer remark and sends it when resolving a discrepancy', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/15') return Promise.resolve({ data: {
        id: 15, fdr_number: 'SBIFD15', bank_name: 'SBI', branch: 'Main',
        status: 'under_scrutiny', lifecycle_state: 'under_review', execution_state: 'completed',
        trust_badge: 'mismatch', declared_data: {},
      } });
      if (url === '/verification/15/report') return Promise.resolve({ data: {
        ocr: { confidence: 0.5, document_format: 'not_checked' },
        bank: { found: false, verification_status: 'gateway_unavailable' },
        discrepancies: [{
          id: 44, field: 'fdr_number', declared_value: 'SBIFD15', extracted_value: '2024FD15',
          source: 'validation_rule', severity: 'high', resolved: false,
          rule_id: 'declared_extracted_fdr_number_match',
        }],
      } });
      if (url === '/fdrs/15/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-15.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    client.post.mockResolvedValue({ data: { id: 44, resolved: true } });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/official/review/15']}>
        <Routes><Route path="/official/review/:id" element={<ScrutinySplitView />} /></Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Resolve discrepancy' }));
    const dialog = screen.getByRole('dialog');
    const save = within(dialog).getByRole('button', { name: 'Mark resolved' });
    expect(save).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText('Resolution remark'), {
      target: { value: 'Checked against original scan' },
    });
    fireEvent.click(save);

    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      '/verification/discrepancies/44/resolve',
      null,
      { params: { remarks: 'Checked against original scan' } },
    ));
  });

  it('allows resuming a stale workflow that is not actually executing', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/21') return Promise.resolve({ data: {
        id: 21, fdr_number: 'SBIFD21', bank_name: 'SBI', branch: 'Main',
        status: 'under_scrutiny', lifecycle_state: 'under_review', execution_state: 'running',
        trust_badge: 'self_declared', declared_data: {},
      } });
      if (url === '/verification/21/report') return Promise.resolve({ data: {
        ocr: {}, bank: {}, discrepancies: [],
        processing: { execution_state: 'running', worker_busy: false },
      } });
      if (url === '/fdrs/21/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-21.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    client.post.mockResolvedValue({ data: { resumed: true, queued: true } });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/official/review/21']}>
        <Routes><Route path="/official/review/:id" element={<ScrutinySplitView />} /></Routes>
      </MemoryRouter>,
    );

    const resume = await screen.findByRole('button', { name: 'Resume verification' });
    expect(resume).toBeEnabled();
    fireEvent.click(resume);

    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      '/verification/21/run',
      null,
      expect.objectContaining({
        headers: expect.objectContaining({ 'Idempotency-Key': expect.stringContaining('scrutiny-retry-21-') }),
      }),
    ));
  });

  it('keeps the scan action disabled while a worker holds a live lease', async () => {
    client.get.mockImplementation((url) => {
      if (url === '/fdrs/22') return Promise.resolve({ data: {
        id: 22, fdr_number: 'SBIFD22', bank_name: 'SBI', branch: 'Main',
        status: 'under_scrutiny', lifecycle_state: 'under_review', execution_state: 'running',
        trust_badge: 'self_declared', declared_data: {},
      } });
      if (url === '/verification/22/report') return Promise.resolve({ data: {
        ocr: {}, bank: {}, discrepancies: [],
        processing: { execution_state: 'running', worker_busy: true },
      } });
      if (url === '/fdrs/22/presigned-url') return Promise.resolve({ data: { url: 'https://storage.test/fdr-22.pdf' } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    renderWithQueryClient(
      <MemoryRouter initialEntries={['/official/review/22']}>
        <Routes><Route path="/official/review/:id" element={<ScrutinySplitView />} /></Routes>
      </MemoryRouter>,
    );

    const busy = await screen.findByRole('button', { name: 'Verification is in progress' });
    expect(busy).toBeDisabled();
  });
});
