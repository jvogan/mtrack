import { z } from 'zod';

/**
 * Which image of a microscope file that holds several: a .lif image, a .czi
 * scene, an .nd2 stage position. A number is the image's position counted
 * from 0 and text is its name, digits included. A request to Python carries
 * the value as given; the command line carries it through `seriesArgument`.
 */
export const seriesInput = z.union([
  z.number().int().min(0).max(100_000),
  z.string().min(1).max(256)
    .refine(value => !/[\u0000-\u001f\u007f]/u.test(value), { message: 'series must be one line of printable text' })
    .superRefine((value, context) => {
      const problem = seriesTextProblem(value);
      if (problem !== null) context.addIssue({ code: 'custom', message: problem });
    }),
]).optional();

/**
 * Why series text selects no image, as Python reads it, or null when it can:
 * `index:` takes whole digits, `name:` takes a name, and other text must not
 * be blank. Every route refuses such text before Python starts, in the same
 * words.
 */
export function seriesTextProblem(text: string): string | null {
  if (text.startsWith('index:')) {
    return /^[0-9]+$/u.test(text.slice('index:'.length)) ? null : 'series index: takes an index counted from 0, as in index:0';
  }
  if (text.startsWith('name:')) {
    return text.slice('name:'.length).trim() === '' ? 'series name: takes the image\'s name, as in name:1' : null;
  }
  return text.trim() === '' ? 'series needs an image index counted from 0 or an image name' : null;
}

/**
 * mt_track's series input, the one that says what series is. The other tools
 * take `seriesInput` without a description: the tool list has a 100 KB budget.
 */
export const describedSeriesInput = seriesInput.describe(
  'Image index from 0 or name, including Fiji titles like "Series 2". Omit to list images.',
);

export type Series = NonNullable<z.infer<typeof seriesInput>>;

export const seriesSelection = z.object({
  index: z.number().int().nonnegative(),
  count: z.number().int().min(2),
});

/** Report the image Python actually opened, in both numbering conventions. */
export function seriesSelectionLine(record: unknown): string {
  if (typeof record !== 'object' || record === null || !('index' in record) || !('count' in record)) return '';
  const { index, count } = record;
  return typeof index === 'number' && Number.isSafeInteger(index) && index >= 0
    && typeof count === 'number' && Number.isSafeInteger(count) && count > 1 && index < count
    ? `Opened mtrack index ${index} (Fiji series ${index + 1}).`
    : '';
}

/**
 * The value of the command line's `--series` option, read by Python as a
 * request's value is read: `index:N` for a number, text that starts with
 * `index:` or `name:` as given, and `name:TEXT` for any other text. The
 * command line reads plain digits as an index, so a name made only of digits
 * is sent with its prefix, and each value selects the same image on the
 * command line as in a request. Each caller writes the option as
 * `--series=<value>`, so a name that starts with a dash stays a value.
 */
export function seriesArgument(series: Series): string {
  if (typeof series === 'number') return `index:${String(series)}`;
  return series.startsWith('index:') || series.startsWith('name:') ? series : `name:${series}`;
}

/**
 * The exit status by which mtrack marks an answer that asks the person for
 * something: which image of a file that holds several, a reader to install,
 * a layout it does not measure. Python makes the answer bounded and worded for
 * every interface, so the connector recognises it by this status alone and
 * passes its text on unchanged.
 */
export const ANSWER_EXIT_STATUS = 3;

/** Python's answer, as an error a tool passes on whole: never cut and never reworded. */
export class PythonAnswer extends Error {}

/**
 * Python's answer when it exited with ANSWER_EXIT_STATUS, else null. mtrack
 * prints the answer last on stderr, after "error: " at the start of a line,
 * and no line inside an answer starts that way (its list rows are indented and
 * image names are escaped). The answer therefore runs from the last such line
 * to the end, without its final line break; warnings and library lines printed
 * before it, even one that starts "error: ", are left out.
 */
export function pythonAnswer(outcome: { readonly exitCode: number | null; readonly stderr: string }): string | null {
  if (outcome.exitCode !== ANSWER_EXIT_STATUS) return null;
  const stderr = outcome.stderr.replace(/\r?\n$/u, '');
  // What mtrack.cli.print_answer prints before the answer.
  const start = [...stderr.matchAll(/^error: /gmu)].at(-1);
  const answer = start === undefined ? stderr : stderr.slice(start.index + start[0].length);
  // A reply is never empty, even when Python printed nothing with the status.
  return answer.trim() === '' ? NO_ANSWER_TEXT : answer;
}

/** The reply when Python exits with ANSWER_EXIT_STATUS and prints no answer. */
export const NO_ANSWER_TEXT = 'mtrack stopped with exit status 3, which marks an answer, but printed no answer text.';

/** Throws Python's answer when the outcome is one. */
export function throwIfAnswer(outcome: { readonly exitCode: number | null; readonly stderr: string }): void {
  const answer = pythonAnswer(outcome);
  if (answer !== null) throw new PythonAnswer(answer);
}
