/**
 * A QC flag's opening sentence, as the command line prints it.
 *
 * Shared by the document projection (structured content) and the text
 * renderer, so both shorten a flag the same way.
 */

/**
 * Python's `mtrack.trust.flag_opening`, character for character. `str.split()`
 * with no argument splits on exactly these characters (JavaScript's `\s` adds
 * U+FEFF and leaves out U+001C-U+001F and U+0085), so the class is spelled out.
 */
const PYTHON_WHITESPACE = /[\t\n\v\f\r \u001c-\u001f\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/u;

/**
 * A flag message's opening sentence: collapse whitespace, cut at the first
 * ". ", keep the head and a full stop. A message with no ". " comes back whole.
 * The command line prints flags this way unless `--verbose`. Every QC message
 * opens with one plain sentence about the finding, and the measured values
 * follow it (`python/tests/test_flag_messages_open_with_one_plain_sentence.py`).
 */
export function flagOpening(message: string): string {
  const text = message.split(PYTHON_WHITESPACE).filter(part => part !== '').join(' ');
  const cut = text.indexOf('. ');
  return cut < 0 ? text : `${text.slice(0, cut)}.`;
}

/** The one sentence that follows a list of shortened flags. */
export function flagOpeningsSentence(where: string): string {
  return `Full flag messages: qc.flags in ${where}.`;
}
