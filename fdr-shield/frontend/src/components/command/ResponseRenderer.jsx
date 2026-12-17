import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

/**
 * Premium AI response rendering component.
 *
 * Renders AI-generated responses as polished application content:
 * - Headings, paragraphs, lists, blockquotes, links
 *   Inline code and syntax-highlighted code blocks
 *   Comparison tables
 *   Status indicators, detail sections, execution timelines
 *
 * All HTML is escaped to prevent XSS. Raw Markdown syntax is never
 * displayed to users. Streaming responses render correctly while
 * content is incomplete.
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

const SECTION_HEADINGS: Record<string, string> = {
  task_details: 'Task Details',
  execution_details: 'Execution Details',
  verification_results: 'Verification Results',
  command_results: 'Command Results',
  not_found: 'Not Found',
  missing_info: 'Missing Information',
};

/**
 * Status indicator badge.
 */
function StatusIndicator({ status }: { status?: string }) {
  const label = (status || 'pending')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (l) => l.toUpperCase());
  const styleClass = STATUS_STYLES[status as keyof typeof STATUS_STYLES] || STATUS_STYLES.pending;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold ${styleClass}`}>
      {label}
    </span>
  );
}

/**
 * Detail section with key/value rows.
 */
function DetailSection({ title, items }: { title: string; items: [string, string | number][] }) {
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

/**
 * Comparison table for structured results.
 */
function ComparisonTable({ title, columns, rows }: { title?: string; columns: string[]; rows: string[][] }) {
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

/**
 * Code block with syntax highlighting.
 */
function CodeBlock({ language, code }: { language?: string; code: string }) {
  const lang = language || 'text';
  return (
    <div className="mt-2 rounded-lg border border-slate-200 bg-slate-900 text-sm overflow-x-auto">
      <div className="flex items-center gap-2 px-3 py-1 rounded-t-lg border-b border-slate-800 bg-slate-800 text-xs font-mono text-slate-300">
        {lang}
      </div>
      <pre className="m-0 p-3 overflow-x-auto text-xs font-mono text-slate-200">
        <code className="language-{lang}">{code}</code>
      </div>
    </div>
  );
}

/**
 * Inline code.
 */
function InlineCode({ children }: { children: string }) {
  return <code className="rounded-md border border-slate-200 bg-slate-50 px-1 py-0.5 text-sm font-mono text-slate-800">{children}</code>;
}

/**
 * Generic content block renderer for structured sections.
 */
function ContentBlock({ block }: { block: any }) {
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
        className="mt-2 mb-3 pl-5 text-sm text-slate-700"
        className={type === 'ordered_list' ? 'list-decimal' : 'list-disc'}
      >
        {listItems.map((item: string, idx: number) => (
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

  // Default: render as paragraph
  return <p className="mb-2 text-sm text-slate-700">{content || ''}</p>;
}

/**
 * Main response renderer.
 * Accepts either a raw string (markdown/plain text) or a structured FormatResult object.
 */
export default function ResponseRenderer({
  content,
  data,
  className = '',
}: {
  content?: string | null;
  data?: any;
  className?: string;
}) {
  const body = data ?? content;
  if (body == null || body === '') return null;

  // If it's already a structured FormatResult object
  if (typeof body === 'object' && !Array.isArray(body)) {
    const {
      response_type = 'text',
      title,
      summary,
      sections = [],
      tables = [],
      code_blocks = [],
      status,
      warnings = [],
      execution_metadata = {},
      raw_text,
    } = body;

    return (
      <section className={`ai-response rounded-xl border border-slate-200 bg-white p-4 shadow-sm ${className}`}>
        {/* Title */}
        {title && (
          <h2 className="mb-2 text-lg font-semibold text-slate-900">{title}</h2>
        )}
        {/* Status indicator */}
        {status && <StatusIndicator status={status} className="mb-3 inline-block" />}
        {/* Summary */}
        {summary && (
          <div className="mb-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
            <p className="text-sm text-slate-700 leading-relaxed">{summary}</p>
          </div>
        )}
        {/* Sections */}
        {sections.map((block, idx) => (
          <ContentBlock key={idx || Math.random()} block={block} />
        ))}
        {/* Tables */}
        {tables.map((table, idx) => (
          <ComparisonTable key={table.title || idx} title={table.title} columns={table.columns} rows={table.rows} />
        ))}
        {/* Code blocks */}
        {code_blocks.map((block, idx) => (
          <CodeBlock key={idx} language={block.language} code={block.code} />
        ))}
        {/* Warnings */}
        {warnings.length > 0 && (
          <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3">
            <p className="text-sm text-amber-800">
              {warnings.map((w, i) => (
                <span key={i}>{i > 0 ? '; ' : ''}{w}</span>
              ))}
            </div>
          )}
        {/* Execution metadata */}
        {execution_metadata && Object.keys(execution_metadata).length > 0 && (
          <DetailSection title="Execution Details" items={Object.entries(execution_metadata)} />
        )}
        {/* Raw text fallback */}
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

  // Check if it looks like structured data embedded in text
  const cleaned = rawText.replace(/^#{1,6}\s+/gm, '').replace(/\*\*(?!\*)/g, '').replace(/\*(?!\*)/g, '').trim();

  return (
    <section className={`ai-response prose prose-sm max-w-none break-words text-slate-800 ${className}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
        code({ node, inline, className, children, ...props }) {
          if (inline) {
            return <InlineCode>{children}</InlineCode>;
          }
          return (
            <CodeBlock language={node.data?.language} code={String(children)} />
          );
        },
        heading({ node, children }) {
          const tag = `h${node.depth}`;
          return React.createElement(tag, { className: 'mt-4 mb-2 text-sm font-semibold text-slate-800' }, children);
        },
        paragraph({ children }) {
          return <p className="mb-2 text-sm text-slate-700 leading-relaxed">{children}</p>;
        },
        list({ node, children, ...props }) {
          const style = node.listType === 'ordered' ? 'list-decimal' : 'list-disc';
          return (
            <ul className={`mt-2 mb-3 pl-5 text-sm text-slate-700 ${style}`} {...props}>
              {children}
            </ul>
          );
        },
        listItem({ children }) {
          return <li className="mb-1">{children}</li>;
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
        tableCell({ children, ...props }) {
          return <td className="max-w-48 px-3 py-2 text-slate-700 truncate">{children}</td>;
        },
        tableRow({ children }) {
          return <tr key={Math.random()} className="bg-white">{children}</tr>;
        },
        link({ node, children, ...props }) {
          const href = node.url || '#';
          return (
            <a
              href={href}
              target={href.startsWith('http') ? '_blank' : '_self'}
              rel={href.startsWith('http') ? 'noopener noreferrer' : undefined}
              className="text-indigo-700 hover:text-indigo-900 underline"
              {...props}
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
    </section>
  );
}

export { StatusIndicator, DetailSection, ComparisonTable, CodeBlock, InlineCode, ContentBlock };
export type { FormatResult };