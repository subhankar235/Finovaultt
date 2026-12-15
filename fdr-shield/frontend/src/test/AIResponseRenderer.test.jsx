import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import AIResponseRenderer from '../components/command/AIResponseRenderer';

describe('AIResponseRenderer', () => {
  it('renders markdown tables as semantic HTML without exposing markdown syntax', () => {
    const { container } = render(<AIResponseRenderer content={'## FDR summary\n\n| Number | Status |\n| --- | --- |\n| FD-12 | **Mismatch**'} />);
    expect(screen.getByRole('heading', { name: 'FDR summary' })).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByText('Mismatch')).toBeInTheDocument();
    expect(container.textContent).not.toContain('**');
    expect(container.textContent).not.toContain('| Number |');
  });

  it('renders structured records into a table without showing raw JSON', () => {
    render(<AIResponseRenderer data={{ response_type: 'fdr_lookup', title: 'FDR records', records: [{ fdr_number: 'FD-99', status: 'mismatch' }] }} />);
    expect(screen.getByRole('heading', { name: 'FDR records' })).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByText('FD-99')).toBeInTheDocument();
    expect(screen.queryByText(/\{"response_type"/)).not.toBeInTheDocument();
  });

  it('parses legacy JSON text into a safe, readable result and omits credential fields', () => {
    render(<AIResponseRenderer content={'{"records":[{"fdr_number":"FD-18","status":"pending","api_key":"never-show"}]}'}/>);
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByText('FD-18')).toBeInTheDocument();
    expect(screen.queryByText('never-show')).not.toBeInTheDocument();
    expect(screen.queryByText(/\{"records"/)).not.toBeInTheDocument();
  });

  it.each([
    ['Information not available.', 'No matching information was returned for this request.'],
    ['Could not fetch data from backend.', 'The request could not be completed with the available information. Please retry or contact an administrator.'],
    ['Traceback (most recent call last): private details', 'This operation could not be completed. Please retry or contact an administrator.'],
  ])('presents unavailable or technical text professionally', (input, expected) => {
    render(<AIResponseRenderer content={input}/>);
    expect(screen.getByText(expected)).toBeInTheDocument();
  });

  it('preserves unfamiliar factual text as a readable fallback', () => {
    render(<AIResponseRenderer content="A custom report found 4 records. One is awaiting official review."/>);
    expect(screen.getByText(/A custom report found 4 records/)).toBeInTheDocument();
    expect(screen.getByText(/awaiting official review/)).toBeInTheDocument();
  });
});
