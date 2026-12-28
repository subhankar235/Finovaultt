import MarkdownContent, { CodeBlock } from './MarkdownContent';

/**
 * Premium notification/structured response renderer.
 * Markdown text is routed through the shared parser; raw text is never
 * rendered as an unparsed Markdown string.
 */

const STATUS_STYLES = {
  succeeded: 'text-green-700 bg-green-50 border-green-200',
  partially_completed: 'text-amber-700 bg-amber-50 border-amber-200',
  failed: 'text-red-700 bg-red-50 border-red-200',
  blocked: 'text-slate-700 bg-slate-50 border-slate-200',
  cancelled: 'text-slate-500 bg-slate-100 border-slate-200',
  awaiting_approval: 'text-indigo-700 bg-indigo-50 border-indigo-200',
  running: 'text-indigo-700 bg-indigo-50 border-indigo-200',
  queued: 'text-slate-600 bg-slate-100 border-slate-200',
  pending: 'text-slate-600 bg-slate-100 border-slate-200',
};

function StatusIndicator({ status }) {
  const key = status || 'pending';
  const label = key.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase());
  const styleClass = STATUS_STYLES[key] || STATUS_STYLES.pending;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${styleClass}`}>
      {label}
    </span>
  );
}

function DetailSection({ title, items }) {
  if (!items || items.length === 0) return null;
  return (
    <section className="mt-4 rounded-lg border border-slate-200 bg-white p-3">
      <h4 className="mb-2 text-xs font-semibold uppercase tracking-tight text-slate-600">{title}</h4>
      <dl className="space-y-1">
        {items.map(([key, value]) => (
          <div key={key} className="flex justify-between gap-3">
            <dt className="text-xs font-medium text-slate-500">{key}</dt>
            <dd className="text-right text-xs font-medium text-slate-800">{String(value)}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function ComparisonTable({ title, columns = [], rows = [] }) {
  if (!rows.length) return null;
  const header = columns.length ? columns : rows[0]?.map((_, index) => `Column ${index + 1}`) || [];
  return (
    <section className="mt-3 rounded-lg border border-slate-200 bg-white">
      {title && (
        <h4 className="px-3 pt-3 text-xs font-semibold uppercase tracking-tight text-slate-600">{title}</h4>
      )}
      <div className="max-w-full overflow-x-auto">
        <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
          <thead className="bg-slate-50">
            <tr>
              {header.map((col, index) => (
                <th key={`${col}-${index}`} className="whitespace-nowrap px-3 py-2 font-semibold text-slate-600">
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {rows.map((row, rowIdx) => (
              <tr key={rowIdx} className={rowIdx % 2 === 1 ? 'bg-slate-50' : 'bg-white'}>
                {row.map((cell, cellIdx) => (
                  <td key={cellIdx} className="max-w-56 px-3 py-2 align-top text-slate-700">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function ContentBlock({ block }) {
  const { type, content, items, title, columns, rows, language, code, status } = block || {};

  if (type === 'heading') {
    return <h3 className="mb-2 mt-4 text-sm font-semibold text-slate-800">{title || content}</h3>;
  }

  if (type === 'paragraph') {
    return <MarkdownContent className="text-sm text-slate-700">{content || ''}</MarkdownContent>;
  }

  if (type === 'bullet_list' || type === 'ordered_list') {
    const listItems = Array.isArray(items) ? items : [content];
    const List = type === 'ordered_list' ? 'ol' : 'ul';
    return (
      <List className={`mt-2 mb-3 space-y-1 pl-5 text-sm text-slate-700 ${type === 'ordered_list' ? 'list-decimal' : 'list-disc'}`}>
        {listItems.map((item, idx) => (
          <li key={`${idx}-${String(item)}`}>{typeof item === 'string' ? item : JSON.stringify(item)}</li>
        ))}
      </List>
    );
  }

  if (type === 'table') {
    return <ComparisonTable title={title} columns={columns || []} rows={rows || []} />;
  }

  if (type === 'code') {
    return <CodeBlock language={language} code={code || content || ''} />;
  }

  if (type === 'detail') {
    return <DetailSection title={title} items={items || []} />;
  }

  if (type === 'status') {
    return <StatusIndicator status={status || content || 'pending'} />;
  }

  return <MarkdownContent className="text-sm text-slate-700">{content || ''}</MarkdownContent>;
}

export default function PremiumResponseRenderer({ content, data, className = '' }) {
  const body = data ?? content;
  if (body == null || body === '') return null;

  if (typeof body === 'object' && !Array.isArray(body)) {
    const {
      trigger_definition,
      recipient,
      status,
      status_label,
      scheduled_for,
      completed_at,
      message,
      details,
      error,
      execution_summary,
      ...rest
    } = body;

    const sections = [];
    if (trigger_definition && typeof trigger_definition === 'object') {
      const items = Object.entries(trigger_definition)
        .filter(([, value]) => value != null && value !== '')
        .map(([key, value]) => [
          key.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase()),
          String(value),
        ]);
      sections.push({ title: 'Schedule Trigger', items });
    }
    if (recipient) {
      sections.push({ title: 'Notification Recipient', items: [['Recipient', String(recipient)]] });
    }
    if (status) {
      sections.push({
        title: 'Execution Status',
        items: [['Status', String(status).replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())]],
      });
    }

    const summary = execution_summary || message || details || error;
    const metadataEntries = Object.entries(rest || {});
    const rawText = typeof content === 'string' ? content : '';

    return (
      <section className={`ai-response rounded-xl border border-slate-200 bg-white p-4 shadow-sm ${className}`}>
        {(status_label || scheduled_for || completed_at) && (
          <h2 className="mb-2 text-lg font-semibold text-slate-800">{status_label || 'Notification Result'}</h2>
        )}
        {summary && (
          <div className="mb-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
            <MarkdownContent className="text-sm text-slate-700">{String(summary)}</MarkdownContent>
          </div>
        )}
        {sections.length > 0 && (
          <div className="mt-3">
            {sections.map((section, idx) => (
              <DetailSection key={idx} title={section.title} items={section.items} />
            ))}
          </div>
        )}
        {metadataEntries.length > 0 && (
          <details className="mt-4 rounded-lg border border-slate-200 bg-white p-3">
            <summary className="cursor-pointer text-xs font-semibold uppercase tracking-tight text-slate-600">Execution Details</summary>
            <dl className="mt-2 space-y-1">
              {metadataEntries.map(([key, value]) => (
                <div key={key} className="flex justify-between gap-3">
                  <dt className="text-xs font-medium text-slate-500">{key.replace(/_/g, ' ')}</dt>
                  <dd className="text-right text-xs font-medium text-slate-800">
                    {value == null ? '—' : typeof value === 'object' ? Array.isArray(value) ? `${value.length} items` : 'Details available' : String(value)}
                  </dd>
                </div>
              ))}
            </dl>
          </details>
        )}
        {rawText && sections.length === 0 && (
          <MarkdownContent className="mt-2 text-sm text-slate-700">{rawText}</MarkdownContent>
        )}
      </section>
    );
  }

  const rawText = String(body ?? '').trim();
  if (!rawText) return null;

  return (
    <section className={`ai-response ${className}`}>
      <MarkdownContent className="text-slate-800">{rawText}</MarkdownContent>
    </section>
  );
}

export { StatusIndicator, DetailSection, ComparisonTable, CodeBlock, ContentBlock };
