import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

/**
 * Premium email notification renderer.
 * Renders structured email delivery results as polished UI components.
 * All HTML is escaped to prevent XSS. Raw Markdown syntax is never shown.
 */

function StatusIndicator({ status }) {
  const label = (status || 'pending')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (l) => l.toUpperCase());
  const styleClass = STATUS_STYLES[status] || STATUS_STYLES.pending;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${styleClass}`}>
      {label}
    </span>
  );
}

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

function DetailSection({ title, items }) {
  if (!items || items.length === 0) return null;
  return (
    <section className="mt-4 rounded-lg border border-slate-200 bg-white p-3">
      <h4 className="mb-2 text-xs font-semibold uppercase tracking-tight text-slate-600">{title}</h4>
      <dl className="space-y-1">
        {items.map(([key, value]) => (
          <div key={key} className="flex justify-between">
            <dt className="text-xs font-medium text-slate-500">{key}</dt>
            <dd className="text-xs font-medium text-slate-800">{String(value)}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function ComparisonTable({ title, columns, rows }) {
  if (!rows || rows.length === 0) return null;
  return (
    <section className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-white">
      {title && (
        <h4 className="mb-2 text-xs font-semibold uppercase tracking-tight text-slate-600">{title}</h4>
      )}
      <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
        <thead className="bg-slate-50">
          <tr>
            {columns.map((col) => (
              <th key={col} className="whitespace-nowrap px-3 py-2 font-semibold text-slate-600">
                {col}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {rows.map((row, rowIdx) => (
            <tr key={rowIdx} className={rowIdx % 2 === 1 ? 'bg-slate-50' : 'bg-white'}>
              {row.map((cell, cellIdx) => (
                <td key={cellIdx} className="max-w-48 px-3 py-2 text-slate-700 truncate">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function CodeBlock({ language, code }) {
  const lang = language || 'text';
  return (
    <div className="mt-2 rounded-lg border border-slate-200 bg-slate-900 text-sm overflow-x-auto">
      <div className="flex items-center gap-2 px-3 py-1 rounded-t-lg border-b border-slate-800 bg-slate-800 text-xs font-mono text-slate-300">
        {lang}
      </div>
      <pre className="m-0 p-3 overflow-x-auto text-xs font-mono text-slate-200">
        <code className={`language-${lang}`}>{code}</code>
      </pre>
    </div>
  );
}

function ContentBlock({ block }) {
  const { type, content, items, title, columns, rows, language, code, recipient } = block || {};

  if (type === 'heading') {
    return (
      <h3 key={title} className="mt-4 mb-2 text-sm font-semibold text-slate-800">
        {title || content}
      </h3>
    );
  }

  if (type === 'paragraph') {
    return (
      <p className="mb-2 text-sm text-slate-700 leading-relaxed">
        {content || ''}
      </p>
    );
  }

  if (type === 'bullet_list' || type === 'ordered_list') {
    const listItems = Array.isArray(items) ? items : [content];
    return (
      <ul
        className={`mt-2 mb-3 pl-5 text-sm text-slate-700 ${type === 'ordered_list' ? 'list-decimal' : 'list-disc'}`}
      >
        {listItems.map((item, idx) => (
          <li key={`${idx}-${item}`}>{item}</li>
        ))}
      </ul>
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

  return <p className="mb-2 text-sm text-slate-700">{content || ''}</p>;
}

export default function ResponseRenderer({
  content,
  data,
  className = '',
}) {
  const body = data ?? content;
  if (body == null || body === '') return null;

  if (typeof body === 'object' && !Array.isArray(body)) {
    const {
      trigger_definition = {},
      trigger_type,
      recipient_mode,
      recipient,
      status,
      status_label,
      scheduled_for,
      completed_at,
      message,
      details,
      provider_message_id,
      error,
      execution_summary,
      recipient_email,
      notification_type,
      provider,
      ...rest
    } = body;

    const sections = [];
    const tables = [];
    const code_blocks = [];

    if (trigger_definition && typeof trigger_definition === 'object') {
      sections.push({
        title: 'Schedule Trigger',
        items: Object.entries(trigger_definition).filter(([, v]) => v != null && v !== '').map(([k, v]) => [k.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase()), String(v)]),
      });
    }

    if (recipient) {
      sections.push({
        title: 'Notification Recipient',
        items: [['Recipient', recipient]],
      });
    }

    if (status) {
      sections.push({
        title: 'Execution Status',
        items: [['Status', status.charAt(0).toUpperCase() + status.slice(1).replace(/_/g, ' ')]],
      });
    }

    const summary = execution_summary || message || details || error;
    const warnings = [];
    const execution_metadata = rest;
    const raw_text = content || '';

    return (
      <section className={`ai-response rounded-xl border border-slate-200 bg-white p-4 shadow-sm ${className}`}>
        {(status_label || scheduled_for || completed_at) && (
          <h2 className="mb-2 text-lg font-semibold text-slate-800">{status_label || 'Notification Result'}</h2>
        )}
        {summary && (
          <div className="mb-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
            <p className="text-sm text-slate-700 leading-relaxed">{String(summary)}</p>
          </div>
        )}
        {sections.length > 0 && (
          <div className="mt-3">
            {sections.map((section, idx) => (
              <DetailSection key={idx} title={section.title} items={section.items} />
            ))}
          </div>
        )}
        {tables.length > 0 && (
          <div className="mt-3">
            {tables.map((table, idx) => (
              <ComparisonTable key={table.title || idx} title={table.title} columns={table.columns} rows={table.rows} />
            ))}
          </div>
        )}
        {code_blocks.length > 0 && (
          <div className="mt-3">
            {code_blocks.map((block, idx) => (
              <CodeBlock key={idx} language={block.language} code={block.code} />
            ))}
          </div>
        )}
        {warnings.length > 0 && (
          <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3">
            <p className="text-sm text-amber-800">
              {warnings.map((w, i) => (
                <span key={i}>{i > 0 ? '; ' : ''}{w}</span>
              ))}
            </p>
          </div>
        )}
        {execution_metadata && Object.keys(execution_metadata).length > 0 && (
          <DetailSection title="Execution Details" items={Object.entries(execution_metadata)} />
        )}
        {raw_text && !sections.length && !tables.length && !code_blocks.length && (
          <div className="mt-2 prose prose-sm max-w-none text-slate-700 leading-relaxed">
            {raw_text}
          </div>
        )}
      </section>
    );
  }

  // Raw text rendering
  const rawText = String(body).trim();
  if (!rawText) return null;

  return (
    <section className={`ai-response prose prose-sm max-w-none break-words text-slate-800 ${className}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
        code({ node, inline, className, children, ...props }) {
          if (inline) {
            return <code className="font-mono text-xs text-indigo-700 bg-indigo-50 px-1">{children}</code>;
          }
          return <CodeBlock language={node.data?.language} code={String(children)} />;
        },
        heading({ node, children }) {
          const tag = `h${node.depth}`;
          return React.createElement(tag, { className: 'mt-4 mb-2 text-sm font-semibold text-slate-800' }, children);
        },
        paragraph({ children }) {
          return <p className="mb-2 text-sm text-slate-700 leading-relaxed">{children}</p>;
        },
        list({ node, children }) {
          const style = node.listType === 'ordered' ? 'list-decimal' : 'list-disc';
          return (
            <ul className={`mt-2 mb-3 pl-5 text-sm text-slate-700 ${style}`}>
              {children}
            </ul>
          );
        },
        table({ children }) {
          return (
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50">
                <tr>{children}</tr>
              </thead>
              <tbody>{children}</tbody>
            </table>
          );
        },
        tableCell({ children }) {
          return <td className="max-w-48 px-3 py-2 text-slate-700 truncate">{children}</td>;
        },
        tableRow({ children }) {
          return <tr key={Math.random()} className="bg-white">{children}</tr>;
        },
        link({ node, children }) {
          const href = node.url || '#';
          return (
            <a
              href={href}
              target={href.startsWith('http') ? '_blank' : '_self'}
              rel={href.startsWith('http') ? 'noopener noreferrer' : undefined}
              className="text-indigo-700 hover:text-indigo-900 underline"
            >
              {children}
            </a>
          );
        },
        blockquote({ children }) {
          return (
            <blockquote className="mt-2 mb-3 pl-4 border-l-4 border-indigo-200 bg-indigo-50 text-sm text-slate-700 italic">
              {children}
            </blockquote>
          );
        },
      }}
    />
    </section>
    );
  }

export { StatusIndicator, DetailSection, ComparisonTable, CodeBlock, ContentBlock };
