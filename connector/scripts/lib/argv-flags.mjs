/**
 * The option names an argv builder in src/python.ts writes, read from its
 * source: `'--flag'` literals and the `--flag=value` template literals used for
 * free text, region shapes and the series selector. Throws when the builder is
 * gone or yields fewer than `minimum` names, since an empty list would pass
 * every comparison while testing nothing.
 */
export function argvFlags(source, builder, minimum = 12) {
  const from = source.indexOf(`export function ${builder}`);
  if (from < 0) throw new Error(`${builder} is no longer declared in src/python.ts`);
  const rest = source.slice(from);
  const to = rest.indexOf('\nexport ', 1);
  const body = to === -1 ? rest : rest.slice(0, to);
  const flags = [...new Set([...body.matchAll(/[`']--([a-z0-9-]+)[=']/gu)].map(match => `--${match[1]}`))];
  if (flags.length < minimum) throw new Error(`only ${flags.length} flags could be read out of ${builder}`);
  return flags;
}

/**
 * The flags a --help text does not list as whole option names: `--series`
 * is not accepted because the help lists `--series-name`.
 */
export function unlistedFlags(flags, help) {
  const listed = new Set(help.match(/--[a-z0-9][a-z0-9-]*/gu) ?? []);
  return flags.filter(flag => !listed.has(flag));
}
