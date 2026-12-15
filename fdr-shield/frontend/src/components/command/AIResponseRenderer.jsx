import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

const technical = /(traceback|validationerror:|importerror:|error executing tool|sqlalchemy|connection refused|internal server error)/i;
const sensitiveKey = /(password|secret|token|api[_-]?key|credential|connection[_-]?string|authorization[_-]?header)/i;
const safeMessage = (value) => {
  if (typeof value !== 'string') return '';
  if (/^(information|data) (is )?not available\.?$/i.test(value.trim())) return 'No matching information was returned for this request.';
  if (/could not fetch data from backend|llm failed to generate response/i.test(value)) return 'The request could not be completed with the available information. Please retry or contact an administrator.';
  return technical.test(value) ? 'This operation could not be completed. Please retry or contact an administrator.' : value;
};
const displayValue = (value) => value == null ? '—'
  : typeof value === 'object' ? Array.isArray(value) ? `${value.length} items` : 'Details available'
    : String(value);

function Records({ records }) {
  if (!records.length) return null;
  const keys = [...new Set(records.flatMap((row) => Object.keys(row || {})))].filter((key) => !key.startsWith('_') && !sensitiveKey.test(key)).slice(0, 7);
  if (!keys.length) return null;
  const label = (key) => key.replaceAll('_', ' ').replace(/\b\w/g, (letter) => letter.toUpperCase());
  return <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200"><table className="min-w-full divide-y divide-slate-200 text-left text-xs"><thead className="bg-slate-50"><tr>{keys.map((key) => <th key={key} className="whitespace-nowrap px-3 py-2 font-semibold text-slate-600">{label(key)}</th>)}</tr></thead><tbody className="divide-y divide-slate-100 bg-white">{records.slice(0, 100).map((row, i) => <tr key={row.id || row.fdr_id || i}>{keys.map((key) => <td key={key} className="max-w-64 px-3 py-2 text-slate-700">{displayValue(row[key])}</td>)}</tr>)}</tbody></table>{records.length > 100 && <p className="px-3 py-2 text-xs text-amber-800">Showing 100 of {records.length} records.</p>}</div>;
}

/** Central user-facing renderer for legacy text/Markdown and structured command results. */
export default function AIResponseRenderer({ content, data, className = '' }) {
  const body = data ?? content;
  if (body == null || body === '') return null;
  if (typeof body === 'object') {
    const records = Array.isArray(body) ? body : body.records || body.results || body.discrepancies || body.unresolved_discrepancies;
    const summary = safeMessage(body.summary || body.answer || body.message || '');
    const title = body.title || body.response_type?.replaceAll('_', ' ');
    const metrics = body.metrics && typeof body.metrics === 'object' ? Object.entries(body.metrics) : [];
    if (records) return <section className={`ai-response ${className}`}>{title && <h3 className="mb-1 font-semibold capitalize text-slate-900">{title}</h3>}{summary && <div className="prose prose-sm max-w-none"><ReactMarkdown remarkPlugins={[remarkGfm]}>{summary}</ReactMarkdown></div>}{body.total_count != null && <p className="mt-2 text-xs text-slate-500">{body.total_count} records</p>}<Records records={records}/></section>;
    if (summary || title || metrics.length) return <section className={`ai-response ${className}`}>{title && <h3 className="mb-1 font-semibold capitalize text-slate-900">{title}</h3>}{summary && <div className="prose prose-sm max-w-none"><ReactMarkdown remarkPlugins={[remarkGfm]}>{summary}</ReactMarkdown></div>}{metrics.length > 0 && <dl className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">{metrics.map(([key, value]) => <div className="rounded-lg border bg-white p-3" key={key}><dt className="text-xs capitalize text-slate-500">{key.replaceAll('_', ' ')}</dt><dd className="mt-1 font-semibold">{String(value)}</dd></div>)}</dl>}</section>;
    return <p className={`text-sm text-slate-600 ${className}`}>Structured result received. Open execution details to inspect available evidence.</p>;
  }
  const rawText = String(body).trim();
  if (/^[\[{]/.test(rawText)) {
    try { return <AIResponseRenderer data={JSON.parse(rawText)} className={className}/>; } catch { /* Preserve invalid/custom prose as text. */ }
  }
  const text = safeMessage(String(body));
  return <div className={`ai-response prose prose-sm max-w-none break-words text-slate-800 ${className}`}><ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown></div>;
}
