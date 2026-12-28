/** Helpers that keep assistant errors and empty replies readable and free of internals. */

export const EMPTY_REPLY_FALLBACK = 'I could not produce a response to that request. Please try rephrasing your question.';

export function isCanceledRequest(error) {
  return Boolean(
    error?.code === 'ERR_CANCELED'
    || error?.name === 'CanceledError'
    || error?.name === 'AbortError'
    || error?.__CANCEL__,
  );
}

export function cleanReply(reply, fallback = EMPTY_REPLY_FALLBACK) {
  const text = typeof reply === 'string' ? reply.trim() : '';
  return text || fallback;
}

export function userFacingError(error, fallback = 'The assistant could not complete that request. Please try again.') {
  const status = error?.response?.status;
  if (!error?.response) {
    return 'We could not reach the assistant. Check your connection and try again.';
  }
  if (status === 401 || status === 403) {
    return 'Your session has expired or you do not have access. Please sign in again.';
  }
  if (status === 408 || status === 504) {
    return 'The request took too long to complete. Please try again.';
  }
  if (status === 429) {
    return 'Too many requests right now. Please wait a moment and try again.';
  }
  if (status >= 500) {
    return 'The assistant is temporarily unavailable. Please try again shortly.';
  }
  if (status === 400 || status === 404 || status === 409 || status === 422) {
    return fallback;
  }
  return fallback;
}

export function commandStatusMessage(status) {
  switch (status) {
    case 'succeeded':
      return 'This request completed successfully.';
    case 'partially_completed':
      return 'Only part of this request could be completed.';
    case 'failed':
      return 'This request could not be completed.';
    case 'blocked':
      return 'This request could not continue with the available information.';
    case 'cancelled':
      return 'This request was cancelled.';
    case 'scheduled':
      return 'This request is scheduled to run later.';
    case 'running':
    case 'confirmed':
      return 'This request is still in progress.';
    default:
      return 'This request has been recorded.';
  }
}
