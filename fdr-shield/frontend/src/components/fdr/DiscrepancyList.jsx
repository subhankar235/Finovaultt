import { fieldLabel, isRegistryDuplicate, observationSummary, severityLabel, sourceLabel } from '../../utils/discrepancies';

function ObservationCard({ item, active, onResolve }) {
  const duplicate = isRegistryDuplicate(item);
  const resolved = Boolean(item?.resolved);
  const high = item?.severity === 'high';
  const tone = duplicate
    ? 'border-amber-200 bg-amber-50'
    : resolved
      ? 'border-slate-200 bg-slate-50'
      : high
        ? 'border-red-200 bg-red-50'
        : 'border-amber-200 bg-amber-50';
  return (
    <li className={`rounded-lg border p-3 text-sm ${tone}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <b>{fieldLabel(item?.field)}</b>
        <span className={resolved ? 'text-slate-600' : high ? 'text-red-700' : 'text-amber-800'}>
          {resolved ? 'Resolved' : duplicate ? 'Registry warning' : severityLabel(item?.severity)}
        </span>
      </div>
      {duplicate ? (
        <p className="mt-1 text-slate-700">{observationSummary(item)}</p>
      ) : (
        <>
          <p className="mt-1 text-slate-700">{observationSummary(item)}</p>
          <p className="mt-1 text-xs text-slate-500">Checked by: {sourceLabel(item?.source)}</p>
        </>
      )}
      {active && !resolved && onResolve && (
        <button
          type="button"
          onClick={() => onResolve(item)}
          className="mt-2 rounded border border-red-300 px-2 py-1 text-xs font-medium text-red-800 hover:bg-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-700"
        >
          Resolve discrepancy
        </button>
      )}
    </li>
  );
}

/**
 * DiscrepancyList
 * Props: items, onResolve, title, emptyTitle, emptyText
 */
export default function DiscrepancyList({
  items,
  onResolve,
  title = 'Discrepancies',
  emptyTitle = 'No discrepancies detected',
  emptyText,
}) {
  const all = Array.isArray(items) ? items : [];
  const open = all.filter((item) => !item?.resolved);
  const resolved = all.filter((item) => item?.resolved);
  return (
    <div className="rounded-xl border bg-white p-4">
      <h2 className="mb-3 font-semibold">{title}</h2>
      {!all.length ? (
        <p className="text-sm text-slate-500">{emptyText || emptyTitle}</p>
      ) : (
        <>
          {open.length ? (
            <ul className="space-y-2">
              {open.map((item, index) => (
                <ObservationCard key={item?.id ?? `open-${index}`} item={item} active onResolve={onResolve} />
              ))}
            </ul>
          ) : (
            <p className="text-sm text-slate-600">No open discrepancies. Resolved items are kept below for reference.</p>
          )}
          {resolved.length > 0 && (
            <details className="mt-4">
              <summary className="cursor-pointer text-sm font-medium text-slate-700">
                Resolved history ({resolved.length})
              </summary>
              <ul className="mt-2 space-y-2">
                {resolved.map((item, index) => (
                  <ObservationCard key={item?.id ?? `resolved-${index}`} item={item} active={false} />
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </div>
  );
}
