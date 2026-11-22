// The reply budget, in one place: a reply says its answer,
// the caveats that change whether the number may be used and one next step in
// at most 60 words above its list of files. Every other sentence goes to the
// summary file the reply lists. Every test that holds a reply to 60 words
// reads the limit, the counter and the two lists below.
import { readFileSync } from 'node:fs';

export const ABOVE_FILES_LIMIT = 60;
// The text is the deliverable, so it is not held to 60 words.
export const ABOVE_FILES_EXEMPT = new Set([
  'mt_methods', // the methods paragraph a person pastes into a paper
  'mt_columns', // the column reference (about 200 words); a shorter one would leave columns unexplained
]);
// Over 60 words and not yet shortened. Take each name out when its reply fits; none is left.
export const ABOVE_FILES_NOT_YET = new Set([]);

const replyText = reply => (typeof reply === 'string' ? reply
  : (reply.content ?? []).filter(part => part.type === 'text').map(part => part.text).join('\n'));

/** The text above the first line that starts a list: "Files", "Wrote", "Files written" or a menu row "- ". */
export function textAboveFiles(reply) {
  const lines = replyText(reply).split('\n');
  const end = lines.findIndex(line => /^\s*(?:Files|Wrote|Files written)\b|^- /u.test(line));
  return lines.slice(0, end < 0 ? lines.length : end).join('\n');
}

/** Words above the list, counted as the proof run counts them. */
export function wordsAboveFiles(reply) {
  return textAboveFiles(reply).split(/\s+/u).filter(Boolean).length;
}

/** The summary file a reply lists (its first file ending in summary.txt), read in full; '' when there is none. */
export function summaryFileOf(reply) {
  const path = replyText(reply).split('\n').find(line => line.startsWith('/') && /summary\.txt$/u.test(line));
  return path === undefined ? '' : readFileSync(path, 'utf8');
}

/** Fails when a tool's reply passes the budget, unless the tool is exempt or not yet shortened. */
export function assertWithinBudget(tool, reply, assert) {
  if (ABOVE_FILES_EXEMPT.has(tool) || ABOVE_FILES_NOT_YET.has(tool)) return;
  const n = wordsAboveFiles(reply);
  assert(n <= ABOVE_FILES_LIMIT, `${tool}: ${n} words above its files, limit ${ABOVE_FILES_LIMIT}:\n${replyText(reply)}`);
}
