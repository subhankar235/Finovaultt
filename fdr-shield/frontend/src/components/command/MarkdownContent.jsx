import { Children, isValidElement, useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Copy } from 'lucide-react';

const TABLE_DELIMITER = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/;

/**
 * Make partially streamed Markdown render cleanly without waiting for the
 * closing fence or table delimiter row.
 */
export function normalizePartialMarkdown(source) {
  let text = String(source ?? '').replace(/\r\n?/g, '\n');
  if (!text.trim()) return '';

  const fences = (text.match(/^\s*```/gm) || []).length;
  if (fences % 2 === 1) text += '\n```';

  const lines = text.split('\n');
  let blockStart = lines.length;
  while (blockStart > 0 && (lines[blockStart - 1].trim() === '' || lines[blockStart - 1].includes('|'))) {
    if (lines[blockStart - 1].trim() === '') break;
    blockStart -= 1;
  }
  const block = lines.slice(blockStart);
  if (
    block.length >= 1
    && block[0].trim().startsWith('|')
    && !block.some((line) => TABLE_DELIMITER.test(line))
  ) {
    const columnCount = Math.max(2, block[0].split('|').filter((cell) => cell.trim() !== '').length);
    const delimiter = `| ${Array.from({ length: columnCount }, () => '---').join(' | ')} |`;
    lines.splice(blockStart + 1, 0, delimiter);
    text = lines.join('\n');
  }

  return text;
}

function sanitizeHref(href) {
  const value = String(href || '').trim();
  if (!value || value.startsWith('//')) return null;
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(value);
  if (scheme && !['http', 'https', 'mailto'].includes(scheme[1].toLowerCase())) return null;
  return value;
}

function extractText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractText).join('');
  if (isValidElement(node)) return extractText(node.props?.children);
  return '';
}

export function CopyButton({ text, label = 'Copy code' }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'absolute';
        area.style.left = '-9999px';
        document.body.appendChild(area);
        area.select();
        document.execCommand?.('copy');
        document.body.removeChild(area);
      }
      setCopied(true);
      clearTimeout(timer.current);
      timer.current = setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  }

  return (
    <button type="button" onClick={copy} aria-label={copied ? 'Copied' : label} className="ai-code-copy">
      {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
      <span>{copied ? 'Copied' : 'Copy'}</span>
    </button>
  );
}

export function CodeBlock({ language, code }) {
  const lang = String(language || 'text').replace(/^language-/, '').toLowerCase();
  const value = String(code ?? '').replace(/\n$/, '');
  return (
    <div className="ai-code-block">
      <div className="ai-code-header">
        <span>{lang}</span>
        <CopyButton text={value} />
      </div>
      <pre tabIndex={0}>
        <code className={`language-${lang}`}>{value}</code>
      </pre>
    </div>
  );
}

export function InlineCode({ children }) {
  return <code className="ai-md-inline-code">{children}</code>;
}

const markdownComponents = {
  h1: ({ node, ...props }) => <h1 className="ai-md-heading" {...props} />,
  h2: ({ node, ...props }) => <h2 className="ai-md-heading" {...props} />,
  h3: ({ node, ...props }) => <h3 className="ai-md-heading" {...props} />,
  h4: ({ node, ...props }) => <h4 className="ai-md-heading" {...props} />,
  h5: ({ node, ...props }) => <h5 className="ai-md-heading" {...props} />,
  h6: ({ node, ...props }) => <h6 className="ai-md-heading" {...props} />,
  p: ({ node, ...props }) => <p {...props} />,
  ul: ({ node, ...props }) => <ul {...props} />,
  ol: ({ node, ...props }) => <ol {...props} />,
  li: ({ node, ...props }) => <li {...props} />,
  hr: ({ node, ...props }) => <hr {...props} />,
  blockquote: ({ node, ...props }) => <blockquote {...props} />,
  strong: ({ node, ...props }) => <strong {...props} />,
  em: ({ node, ...props }) => <em {...props} />,
  del: ({ node, ...props }) => <del {...props} />,
  a: ({ node, href, children, ...props }) => {
    const safeHref = sanitizeHref(href);
    if (!safeHref) return <span {...props}>{children}</span>;
    const external = /^https?:\/\//i.test(safeHref);
    return (
      <a
        href={safeHref}
        {...props}
        {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
      >
        {children}
      </a>
    );
  },
  pre: ({ children }) => {
    const codeElement = Children.toArray(children).find((child) => isValidElement(child));
    if (!codeElement) return <pre>{children}</pre>;
    const className = codeElement.props?.className || '';
    const language = /language-([\w-]+)/.exec(className)?.[1];
    return <CodeBlock language={language} code={extractText(codeElement.props?.children)} />;
  },
  code: ({ node, className = '', children, ...props }) => {
    if (/\blanguage-/.test(className)) {
      return <code className={className} {...props}>{children}</code>;
    }
    return <code className={`ai-md-inline-code ${className}`.trim()} {...props}>{children}</code>;
  },
  table: ({ node, ...props }) => (
    <div className="ai-md-table-wrap" tabIndex={0}>
      <table {...props} />
    </div>
  ),
  thead: ({ node, ...props }) => <thead {...props} />,
  tbody: ({ node, ...props }) => <tbody {...props} />,
  tr: ({ node, ...props }) => <tr {...props} />,
  th: ({ node, ...props }) => <th {...props} />,
  td: ({ node, ...props }) => <td {...props} />,
  input: (props) => <input {...props} disabled />,
};

/** Shared, safe Markdown renderer used by every user-facing assistant surface. */
export default function MarkdownContent({ children, className = '' }) {
  const source = normalizePartialMarkdown(children);
  if (!source.trim()) return null;
  return (
    <div className={`ai-markdown ${className}`.trim()}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
        {source}
      </ReactMarkdown>
    </div>
  );
}
