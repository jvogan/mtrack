/**
 * What an assistant is handed when it connects: the server instructions and
 * the tool list.
 *
 * The tool list carries each tool's output schema at its top level only: the
 * field names, their JSON types and which fields are required. Nested objects
 * and arrays appear as bare {"type": "object"} and {"type": "array"}. The full output schemas (174
 * KB of the 270 KB list on 2026-11-17) still check every reply: `checkReplies`
 * wraps each handler and validates its structuredContent against the full
 * schema, with the error the SDK itself raises, before the SDK validates it
 * again against the top-level schema. Nothing in a reply changes.
 */
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { ErrorCode, McpError, type CallToolResult } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';

/**
 * The `instructions` of the initialize result: what a fresh assistant reads
 * first. Every tool named here is registered (a regression test checks it).
 */
export const SERVER_INSTRUCTIONS = [
  'mtrack tracks growing microtubule ends (EB comets) in fluorescence movies and reports growth rates with their trust status.',
  '',
  '- Track a movie: mt_track; several by group: mt_track_many.',
  '- Show tracks: mt_export_viewer; its Colour menu: Track, Direction (green away from the cell body, red toward), Speed.',
  '- Viewer marks: mt_marks. Spot inspection: mt_look.',
  '- Numbers as text: mt_summarize. Compare runs already tracked: mt_stats_table.',
  '- Kymograph: mt_kymograph; auto with result_path follows the busiest comet routes; track follows a track; line takes [y, x] points. Streaks measured are not comets.',
  '- Z-stack: mt_track_planes compares planes; mt_track takes z (one plane) or merges all (brightest pixel). Tracking is 2-D. Planes and channels count from 0.',
  '- Another detector\'s spots: mt_track with detections_path (CSV columns frame, y_px, x_px). Another tool\'s tracks: mt_import_tracks. Either against mtrack\'s or mt_synth\'s truth: mt_compare.',
  '- Exports: csv_prefix or mt_export; tracks-csv reads back in. What each column means: mt_columns.',
  '- Where comets disappear, or numbers by region: mt_regions. "Can I trust it?": mt_check. Methods text: mt_methods. Known answer: mt_synth.',
  '',
  'If a reply says "Still running" or asks you to repeat the call, resend it unchanged.',
  '',
  'A tracking reply opens with the growth-rate line: the rate, its trust status and the reason. A speed in pixels per frame is uncalibrated and has no trust status.',
].join('\n');

type Def = {
  type: string;
  innerType?: z.ZodType;
  options?: readonly z.ZodType[];
  shape?: Record<string, z.ZodType>;
};

const defOf = (schema: z.ZodType): Def => (schema as unknown as { _zod: { def: Def } })._zod.def;

/** One field, kept to its JSON type; it accepts everything the full field accepts. */
function topLevelField(schema: z.ZodType): z.ZodType {
  const def = defOf(schema);
  switch (def.type) {
    case 'optional':
    case 'default':
    case 'prefault':
    case 'catch':
      return topLevelField(def.innerType!).optional();
    case 'nullable':
      return topLevelField(def.innerType!).nullable();
    case 'readonly':
      return topLevelField(def.innerType!);
    case 'string': return z.string();
    case 'number': return z.number();
    case 'boolean': return z.boolean();
    case 'null': return z.null();
    // A constant or a choice is listed by its type: the schema names are internal.
    case 'enum': return z.string();
    case 'literal': {
      const values = (schema as unknown as { _zod: { def: { values: unknown[] } } })._zod.def.values;
      const kinds = new Set(values.map(value => (value === null ? 'null' : typeof value)));
      if (kinds.size !== 1) return z.unknown();
      const kind = [...kinds][0];
      return kind === 'string' ? z.string() : kind === 'number' ? z.number() : kind === 'boolean' ? z.boolean() : kind === 'null' ? z.null() : z.unknown();
    }
    // Listed as a bare JSON type, {"type": "object"} or {"type": "array"}.
    case 'object':
    case 'record':
      return z.unknown().meta({ type: 'object' });
    case 'array':
    case 'tuple':
      return z.unknown().meta({ type: 'array' });
    case 'union': {
      const options = def.options!.map(topLevelField);
      // A union with an object or array member is listed without a type.
      return options.some(option => defOf(option).type === 'unknown') ? z.unknown() : z.union(options as [z.ZodType, z.ZodType, ...z.ZodType[]]);
    }
    default:
      return z.unknown();
  }
}

/** The output schema the tool list carries: the full schema's top level. */
export function topLevelSchema(schema: z.ZodType): z.ZodType {
  const def = defOf(schema);
  const fields = def.type === 'object' && def.shape !== undefined
    ? Object.fromEntries(Object.entries(def.shape).map(([key, field]) => [key, topLevelField(field)]))
    : {};
  // The listed projection uses keywords shared by JSON Schema drafts, and
  // additional properties are allowed by default. Avoid repeating those defaults.
  return z.looseObject(fields).meta({ $schema: undefined, additionalProperties: undefined });
}

/** The SDK's own check (McpServer.validateToolOutput), run against the full schema. */
async function checkReply(tool: string, schema: z.ZodType, result: CallToolResult): Promise<void> {
  if (!('content' in result) || result.isError === true) return;
  if (!result.structuredContent) {
    throw new McpError(ErrorCode.InvalidParams, `Output validation error: Tool ${tool} has an output schema but no structured content was provided`);
  }
  const parsed = await schema.safeParseAsync(result.structuredContent);
  if (!parsed.success) {
    const message = parsed.error.issues
      .map(issue => (issue.path.length === 0 ? issue.message : `${issue.path.join('.')}: ${issue.message}`)).join('; ');
    throw new McpError(ErrorCode.InvalidParams, `Output validation error: Invalid structured content for tool ${tool}: ${message}`);
  }
}

/**
 * From here on, every tool registered on `server` lists only the top level of
 * its output schema and checks each reply against the full one.
 */
export function checkReplies(server: McpServer): void {
  const register = server.registerTool.bind(server) as (name: string, config: Record<string, unknown>, callback: (...args: unknown[]) => unknown) => unknown;
  const replacement = (name: string, config: Record<string, unknown>, callback: (...args: unknown[]) => unknown): unknown => {
    const full = config['outputSchema'] as z.ZodType | undefined;
    if (full === undefined) return register(name, config, callback);
    const checked = async (...args: unknown[]): Promise<CallToolResult> => {
      const result = await callback(...args) as CallToolResult;
      await checkReply(name, full, result);
      return result;
    };
    return register(name, { ...config, outputSchema: topLevelSchema(full) }, checked);
  };
  server.registerTool = replacement as unknown as McpServer['registerTool'];
}
