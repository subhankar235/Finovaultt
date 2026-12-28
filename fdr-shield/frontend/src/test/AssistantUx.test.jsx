import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { client } from '../api/client';
import MarkdownContent from '../components/command/MarkdownContent';
import { InstitutionAssistant } from '../pages/institution/InstitutionOperations';
import CommandCenter from '../pages/bureau/CommandCenter';

vi.mock('../api/client', () => ({ client: { post: vi.fn(), get: vi.fn(), patch: vi.fn() } }));

function renderWithQueryClient(ui) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  client.get.mockResolvedValue({ data: [] });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('MarkdownContent', () => {
  it('renders GFM headings, emphasis, nested lists, quotes, rules, tables, safe links and copyable code', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    const markdown = [
      '# Summary',
      '',
      '**Bold** and *italic* and ~~old~~',
      '',
      '1. First',
      '   - Nested item',
      '2. Second',
      '',
      '> Quoted guidance',
      '',
      '---',
      '',
      '| Name | Status |',
      '| --- | --- |',
      '| FD-1 | **Pending** |',
      '',
      'Use `inline code`.',
      '',
      '[Safe link](https://example.com/policy) and [Unsafe](javascript:alert(1))',
      '',
      '```js',
      'const answer = 42;',
      '```',
    ].join('\n');

    const { container } = render(<MarkdownContent>{markdown}</MarkdownContent>);

    expect(screen.getByRole('heading', { level: 1, name: 'Summary' })).toBeInTheDocument();
    expect(screen.getByText('Bold').tagName).toBe('STRONG');
    expect(screen.getByText('italic').tagName).toBe('EM');
    expect(screen.getByText('old').tagName).toBe('DEL');

    const lists = screen.getAllByRole('list');
    expect(lists.some((list) => list.tagName === 'OL')).toBe(true);
    expect(lists.some((list) => list.tagName === 'UL')).toBe(true);
    expect(screen.getByText('Nested item').closest('ul')).toBeInTheDocument();

    expect(screen.getByText('Quoted guidance').closest('blockquote')).toBeInTheDocument();
    expect(screen.getByRole('separator')).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Name' })).toBeInTheDocument();
    expect(screen.getByText('inline code').tagName).toBe('CODE');

    const safeLink = screen.getByRole('link', { name: 'Safe link' });
    expect(safeLink).toHaveAttribute('href', 'https://example.com/policy');
    expect(safeLink).toHaveAttribute('target', '_blank');
    expect(safeLink).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.queryByRole('link', { name: 'Unsafe' })).not.toBeInTheDocument();

    expect(container.querySelector('.ai-code-block')).toBeInTheDocument();
    expect(screen.getByText('const answer = 42;')).toBeInTheDocument();
    expect(container.textContent).not.toContain('```');
    expect(container.textContent).not.toContain('| Name | Status |');

    fireEvent.click(screen.getByRole('button', { name: 'Copy code' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('const answer = 42;'));
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument();
  });

  it('renders partially streamed Markdown without waiting for closing syntax', () => {
    const { container, rerender } = render(
      <MarkdownContent>{'Here is an example:\n```python\nprint("hello")'}</MarkdownContent>,
    );
    expect(screen.getByRole('button', { name: 'Copy code' })).toBeInTheDocument();
    expect(container.textContent).toContain('print("hello")');
    expect(container.textContent).not.toContain('```');

    rerender(<MarkdownContent>{'| Field | Value |\n| Amount | 1000'}</MarkdownContent>);
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Field' })).toBeInTheDocument();
    expect(screen.getByText('1000')).toBeInTheDocument();
  });
});

describe('InstitutionAssistant', () => {
  function openAssistant() {
    render(<InstitutionAssistant />);
    fireEvent.click(screen.getByRole('button', { name: 'Open institution assistance' }));
    return screen.getByRole('dialog', { name: 'Institution assistance' });
  }

  function ask(text) {
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: text } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  }

  it('shows an answer skeleton, hides internal execution data, renders Markdown and keeps conversation history', async () => {
    let resolveFirst;
    client.post.mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }));
    const dialog = openAssistant();
    ask('What is the status of FDR-12?');

    expect(screen.getByRole('status', { name: 'Preparing answer' })).toBeInTheDocument();
    expect(screen.queryByText(/checking your institution/i)).not.toBeInTheDocument();
    expect(client.post).toHaveBeenCalledTimes(1);
    expect(client.post).toHaveBeenCalledWith(
      '/institution/assistant/messages',
      { message: 'What is the status of FDR-12?', conversation_id: null },
      expect.objectContaining({ signal: expect.anything() }),
    );

    await act(async () => {
      resolveFirst({
        data: {
          conversation_id: 42,
          reply: '## Summary\n\nYour FDR is **valid**.\n\n- Item one\n- Item two',
          source_tag: 'llm-institution-grounded-node',
          execution_status: 'completed',
          execution_status_detail: 'supervisor -> tool:get_fdr',
          next_action: 'call_refresh_tool',
          citations: [{ source_reference: 'INTERNAL-DOC-42' }],
          tool_results: [{ tool_name: 'get_fdr', status: 'succeeded', error: null }],
        },
      });
    });

    expect(await screen.findByRole('heading', { level: 2, name: 'Summary' })).toBeInTheDocument();
    expect(screen.getByText('valid').tagName).toBe('STRONG');
    expect(screen.queryByRole('status', { name: 'Preparing answer' })).not.toBeInTheDocument();
    expect(dialog.textContent).not.toContain('llm-institution-grounded-node');
    expect(dialog.textContent).not.toContain('supervisor');
    expect(dialog.textContent).not.toContain('get_fdr');
    expect(dialog.textContent).not.toContain('INTERNAL-DOC-42');
    expect(dialog.textContent).not.toContain('Tool results');
    expect(dialog.textContent).not.toContain('Next action');
    expect(dialog.textContent).not.toContain('Execution:');
    expect(dialog.textContent).not.toContain('Source:');

    client.post.mockResolvedValueOnce({ data: { conversation_id: 42, reply: 'Follow-up answer is ready.' } });
    ask('Can you explain more?');
    expect(await screen.findByText('Follow-up answer is ready.')).toBeInTheDocument();
    expect(client.post).toHaveBeenLastCalledWith(
      '/institution/assistant/messages',
      { message: 'Can you explain more?', conversation_id: 42 },
      expect.objectContaining({ signal: expect.anything() }),
    );
    expect(screen.getByText('What is the status of FDR-12?')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Summary' })).toBeInTheDocument();
  });

  it('keeps confirmation functional while showing only user-facing wording', async () => {
    client.post.mockResolvedValueOnce({
      data: {
        conversation_id: 7,
        reply: 'I can update this, but I need your approval first.',
        requires_confirmation: true,
        tool_results: [
          { tool_name: 'update_contact', status: 'confirmation_required', data: {
            confirmation_token: 'secret-confirmation-token',
            tool_name: 'update_contact',
            expires_at: '2030-01-01T10:00:00Z',
          } },
          { tool_name: 'get_profile', status: 'succeeded', data: {} },
        ],
      },
    });
    const dialog = openAssistant();
    ask('Please update my contact email.');

    expect(await screen.findByText('Approve this action?')).toBeInTheDocument();
    expect(dialog.textContent).not.toContain('update_contact');
    expect(dialog.textContent).not.toContain('confirmation_required');
    expect(dialog.textContent).not.toContain('secret-confirmation-token');
    expect(dialog.textContent).not.toContain('get_profile');
    expect(screen.getByText(/expires/i)).toBeInTheDocument();

    client.post.mockResolvedValueOnce({ data: { conversation_id: 7, reply: 'The update has been applied.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    expect(await screen.findByText('The update has been applied.')).toBeInTheDocument();
    expect(client.post).toHaveBeenCalledTimes(2);
    const confirmCall = client.post.mock.calls[1];
    expect(confirmCall[0]).toBe('/institution/assistant/messages');
    expect(confirmCall[1]).toMatchObject({
      message: 'Confirm this action',
      conversation_id: 7,
      confirmation_token: 'secret-confirmation-token',
      approved: true,
    });
    expect(confirmCall[1].idempotency_key).toBeTruthy();
    expect(screen.queryByText('Approve this action?')).not.toBeInTheDocument();
  });

  it('shows a clean error, retries without duplicating the user message, and handles empty replies', async () => {
    client.post.mockRejectedValueOnce({
      response: { status: 500, data: { detail: 'Traceback: internal stack secret' } },
    });
    openAssistant();
    ask('Status?');

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/temporarily unavailable/i);
    expect(alert).not.toHaveTextContent(/traceback|internal stack|secret/i);
    expect(screen.queryByText(/checking your institution/i)).not.toBeInTheDocument();

    client.post.mockResolvedValueOnce({ data: { conversation_id: 9, reply: '   ' } });
    fireEvent.click(within(alert).getByRole('button', { name: /try again/i }));

    expect(await screen.findByText(/could not produce a response/i)).toBeInTheDocument();
    expect(client.post).toHaveBeenCalledTimes(2);
    expect(screen.getAllByText('Status?')).toHaveLength(1);
    expect(screen.queryByRole('status', { name: 'Preparing answer' })).not.toBeInTheDocument();
  });

  it('ignores duplicate submissions while a request is in flight', async () => {
    let resolvePost;
    client.post.mockImplementationOnce(() => new Promise((resolve) => { resolvePost = resolve; }));
    openAssistant();
    ask('Only send me once');
    const form = screen.getByLabelText('Message').closest('form');
    fireEvent.submit(form);
    fireEvent.submit(form);

    expect(client.post).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText('Only send me once')).toHaveLength(1);
    await act(async () => {
      resolvePost({ data: { conversation_id: 5, reply: 'Done once.' } });
    });
    expect(await screen.findByText('Done once.')).toBeInTheDocument();
  });

  it('cancels an in-flight request and clears the skeleton', async () => {
    client.post.mockImplementationOnce((url, body, config) => new Promise((resolve, reject) => {
      config.signal.addEventListener('abort', () => {
        const error = new Error('canceled');
        error.name = 'CanceledError';
        error.code = 'ERR_CANCELED';
        reject(error);
      });
    }));
    openAssistant();
    ask('This request will be stopped');

    expect(screen.getByRole('status', { name: 'Preparing answer' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop response' }));

    expect(await screen.findByText(/Response stopped/i)).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Preparing answer' })).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('CommandCenter conversational UX', () => {
  function ask(text) {
    fireEvent.change(screen.getByLabelText('Ask a question or describe an FDR task'), { target: { value: text } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  }

  it('shows an answer skeleton while waiting and renders the reply as Markdown', async () => {
    let resolvePost;
    client.post.mockImplementationOnce(() => new Promise((resolve) => { resolvePost = resolve; }));
    renderWithQueryClient(<MemoryRouter><CommandCenter /></MemoryRouter>);
    ask('Hello there');

    expect(screen.getByRole('status', { name: 'Preparing answer' })).toBeInTheDocument();
    expect(screen.queryByText(/Preparing the authorized response/i)).not.toBeInTheDocument();
    await waitFor(() => expect(resolvePost).toBeTypeOf('function'));

    await act(async () => {
      resolvePost({ data: { mode: 'chat', reply: '**Hello** — how can I help?', interpreter: 'llm-chat' } });
    });
    expect(await screen.findByText('Hello')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Preparing answer' })).not.toBeInTheDocument();
  });

  it('shows a clean error, supports retrying, and replaces empty replies with a friendly fallback', async () => {
    client.post.mockRejectedValueOnce({
      response: { status: 500, data: { detail: 'Traceback secret internals' } },
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter /></MemoryRouter>);
    ask('Please fail once');

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/temporarily unavailable/i);
    expect(alert).not.toHaveTextContent(/traceback|secret internals/i);

    client.post.mockResolvedValueOnce({ data: { mode: 'chat', reply: '   ', interpreter: 'llm-chat' } });
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText(/could not produce a response/i)).toBeInTheDocument();
    expect(client.post).toHaveBeenCalledTimes(2);
  });

  it('removes the pending conversational placeholder once a request becomes an action plan', async () => {
    client.post.mockResolvedValueOnce({
      data: {
        mode: 'action', command_id: 33, status: 'planned', plan_hash: 'plan-33',
        requires_confirmation: false, queued: false,
        plan: [{ step: 1, tool: 'list_recent_fdrs', effect_summary: 'List recent FDRs' }],
      },
    });
    renderWithQueryClient(<MemoryRouter><CommandCenter /></MemoryRouter>);
    ask('List recent records');

    expect(await screen.findByRole('heading', { name: 'Execution plan' })).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Preparing answer' })).not.toBeInTheDocument();
    expect(screen.queryByText(/Preparing the authorized response/i)).not.toBeInTheDocument();
  });

  it('ignores duplicate submissions while a request is in flight', async () => {
    let resolvePost;
    client.post.mockImplementationOnce(() => new Promise((resolve) => { resolvePost = resolve; }));
    renderWithQueryClient(<MemoryRouter><CommandCenter /></MemoryRouter>);
    ask('Only one request');
    const form = screen.getByLabelText('Ask a question or describe an FDR task').closest('form');
    await waitFor(() => expect(client.post).toHaveBeenCalledTimes(1));
    fireEvent.submit(form);
    fireEvent.submit(form);

    expect(client.post).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText('Only one request')).toHaveLength(1);
    await act(async () => {
      resolvePost({ data: { mode: 'chat', reply: 'Handled once.', interpreter: 'llm-chat' } });
    });
    expect(await screen.findByText(/Handled once\./)).toBeInTheDocument();
  });

  it('cancels an in-flight request without leaving a skeleton or error behind', async () => {
    client.post.mockImplementationOnce((url, body, config) => new Promise((resolve, reject) => {
      config.signal.addEventListener('abort', () => {
        const error = new Error('canceled');
        error.name = 'CanceledError';
        error.code = 'ERR_CANCELED';
        reject(error);
      });
    }));
    renderWithQueryClient(<MemoryRouter><CommandCenter /></MemoryRouter>);
    ask('Stop this request');

    expect(screen.getByRole('status', { name: 'Preparing answer' })).toBeInTheDocument();
    await waitFor(() => expect(client.post).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'Stop response' }));

    await waitFor(() => {
      expect(screen.queryByRole('status', { name: 'Preparing answer' })).not.toBeInTheDocument();
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByText('Stop this request')).not.toBeInTheDocument();
  });
});
