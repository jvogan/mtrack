/**
 * One wall-clock deadline covers the entire tool call, including input and output hashes
 * and the Python child. Outputs Python has already written get at least
 * `RECEIPT_GRACE_MS` to finish their receipt hashes. At about 1 GB/s, 30 s covers tens of
 * gigabytes.
 */

export const RECEIPT_GRACE_MS = 30_000;

export interface CallDeadline {
  /** The limit the caller asked for, in milliseconds. */
  readonly timeoutMs: number;
  /** Epoch milliseconds at which the limit passes. */
  readonly at: number;
  /** Milliseconds left before the limit, never below 0. */
  remainingMs(): number;
  /** Epoch milliseconds after which hashing the receipt of a written output stops. */
  receiptDeadline(): number;
}

export function callDeadline(timeoutMs: number, now: () => number = Date.now): CallDeadline {
  const at = now() + timeoutMs;
  return {
    timeoutMs,
    at,
    remainingMs: () => Math.max(0, at - now()),
    receiptDeadline: () => Math.max(at, now() + RECEIPT_GRACE_MS),
  };
}

/** The refusal when an earlier phase used the whole limit before Python could start. */
export function limitPassedBeforeRun(deadline: CallDeadline, tool: string): Error {
  return new Error(
    `${tool} used its whole ${Math.round(deadline.timeoutMs / 1000)} s limit before Python started: `
    + 'timeout_s covers hashing the inputs, the run and its receipts together. Raise timeout_s, '
    + 'or check that each input path names the intended file.',
  );
}
