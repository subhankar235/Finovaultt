/**
 * Answer-shaped loading placeholder that mirrors the rhythm of a real reply
 * instead of exposing backend status text. Animation is disabled through the
 * shared prefers-reduced-motion rule in index.css.
 */
export default function AnswerSkeleton({ className = '' }) {
  return (
    <div role="status" aria-live="polite" aria-label="Preparing answer" className={`answer-skeleton ${className}`.trim()}>
      <span className="sr-only">Preparing answer…</span>
      <div aria-hidden="true" className="space-y-2.5">
        <div className="answer-skeleton-line h-4 w-2/5" />
        <div className="answer-skeleton-line w-full" />
        <div className="answer-skeleton-line w-11/12" />
        <div className="answer-skeleton-line w-4/5" />
        <div className="grid grid-cols-2 gap-2 pt-1">
          <div className="answer-skeleton-line h-12 rounded-lg" />
          <div className="answer-skeleton-line h-12 rounded-lg" />
        </div>
      </div>
    </div>
  );
}
