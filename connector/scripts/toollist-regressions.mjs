import assert from 'node:assert/strict';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { z } from 'zod';

/** Whitespace tokens, as the description budgets count them. */
const words = text => text.split(/\s+/u).filter(Boolean).length;

/**
 * Check that server instructions name registered tools and that the tool
 * list stays under 100 KB with shallow schemas. The full schemas still
 * validate replies. Also check error replies and deduplication of the region
 * and shared movie count.
 */
export async function testWhatTheAssistantIsHanded({ modules, withClient, pass }) {
  let listBytes;
  await withClient({}, async client => {
    const { tools } = await client.listTools();
    const names = new Set(tools.map(tool => tool.name));
    listBytes = Buffer.byteLength(JSON.stringify({ tools }));
    assert(listBytes <= 99_500, `tools/list is ${listBytes} bytes; keep 500 bytes spare in the 100,000-byte budget`);

    // K1: the instructions exist, are short, and name only registered tools.
    const instructions = client.getInstructions();
    assert(typeof instructions === 'string' && instructions.length > 0, 'the server sends no instructions');
    assert(instructions.length < 1600, `the instructions are ${instructions.length} characters`);
    assert(words(instructions) <= 220, `the instructions are ${words(instructions)} words`);
    const named = [...new Set(instructions.match(/\bmt_[a-z_]+\b/gu) ?? [])];
    assert(named.length >= 10, `the instructions name ${named.length} tools`);
    for (const name of named) assert(names.has(name), `the instructions name ${name}, which is not registered`);
    assert.match(instructions.split('\n')[0], /^mtrack tracks /u, 'the instructions do not open with what mtrack does');
    assert.match(instructions, /Still running/u);
    assert.match(instructions, /mt_columns/u, 'the instructions do not say where the column meanings are');
    // The last line states what a reply's first line holds; it orders no wording.
    assert.match(instructions, /A tracking reply opens with the growth-rate line: the rate, its trust status and the reason\./u);
    assert.doesNotMatch(instructions, /\b(Never|To the person|say so|quote)\b/iu);

    // "Open the viewer" goes to the page every host shows; the docked panel only when asked for by name.
    const describe = name => tools.find(tool => tool.name === name).description;
    assert.match(describe('mt_view'), /^Use only when the person asks for the docked panel by name; for "open the viewer" or "show me the tracks", call mt_export_viewer\./u);
    assert.match(describe('mt_export_viewer'), /^Use for "show me the tracks" or "open the viewer": /u);
    assert.doesNotMatch(describe('mt_view'), /Read-only/u, 'mt_view may write the page where the host has no panel');
    // The runs mt_check makes, as check.py makes them: two more when only the 1x run gives a rate.
    assert.match(describe('mt_check'), /0\.75, 1 and 1\.5 times the linking distance \(adding 0\.9 and 1\.1 when only 1x gives a rate\)/u);

    // K2: descriptions say when to use the tool, briefly, without internal names.
    for (const tool of tools) {
      assert(words(tool.description) <= 60, `${tool.name} description is ${words(tool.description)} words`);
      assert.match(tool.description, /^(?:Use |Used by )/u, `${tool.name} description does not open with when to use it`);
      // A host that keeps one sentence cuts at the first "?", "!" or full stop: that cut must be the whole first sentence.
      const end = tool.description.search(/[?!]|\.(?=["'”’)]?(?:\s|$))/u);
      const first = tool.description.slice(0, end + 1);
      assert(end > 0 && tool.description[end] === '.', `${tool.name}: a host keeping one sentence shows only ${JSON.stringify(first)}`);
      assert.equal((first.match(/"/gu) ?? []).length % 2, 0, `${tool.name}: its first sentence ends inside a quote: ${first}`);
      assert.doesNotMatch(first, /\b(?:e\.g|i\.e|etc|vs|cf|approx)\.$/u, `${tool.name}: its first sentence stops at an abbreviation: ${first}`);
      for (const [input, schema] of Object.entries(tool.inputSchema.properties ?? {})) {
        const text = schema.description ?? '';
        // The assay bands are what an assistant chooses by, and
        // python/tests/test_connector_assays_match_qc.py checks them against qc.py.
        if (input !== 'assay') assert(words(text) <= 25, `${tool.name}.${input} description is ${words(text)} words`);
        assert.doesNotMatch(text, /mtrack\.[a-z_.]+\.v\d|JSON document|MTRACK_[A-Z_]+/u, `${tool.name}.${input} names an internal format`);
      }
      assert.doesNotMatch(tool.description, /mtrack\.[a-z_.]+\.v\d|MTRACK_[A-Z_]+/u, `${tool.name} names an internal format`);
      // The listed output schema is the full one's top level: no nested fields.
      if (tool.outputSchema !== undefined) {
        for (const [field, schema] of Object.entries(tool.outputSchema.properties ?? {})) {
          const nested = JSON.stringify(schema).match(/"properties":\{"/u);
          assert.equal(nested, null, `${tool.name}.${field} lists nested fields`);
        }
      }
    }

    // K2c: one tool call returns the field dictionary, CSV columns included.
    const columns = await client.callTool({ name: 'mt_columns', arguments: {} });
    assert.notEqual(columns.isError, true);
    const dictionary = columns.content[0].text;
    for (const term of ['PREFIX_tracks.csv', 'PREFIX_segments.csv', 'PREFIX_points.csv', 'counts_for_growth_rate', 'censored']) {
      assert(dictionary.includes(term), `mt_columns omits ${term}`);
    }
    const resource = await client.readResource({ uri: 'mtrack://reading-result-files' });
    assert.equal(resource.contents[0].text, dictionary, 'the resource and mt_columns disagree');
    // The points columns are named in the order of the CSV header Python writes.
    const { readFileSync } = await import('node:fs');
    const io = readFileSync(new URL('../../python/src/mtrack/io.py', import.meta.url), 'utf8');
    const header = [...io.match(/^POINTS_CSV_COLUMNS = \[([^\]]*)\]/mu)[1].matchAll(/"([a-z_]+)"/gu)].map(match => match[1]);
    const pointsLine = dictionary.split('\n').find(line => line.startsWith('PREFIX_points.csv'));
    const pointsNamed = pointsLine.slice(0, pointsLine.indexOf('. ')).match(/\b[a-z]+(?:_[a-z]+)*\b/gu).filter(word => header.includes(word));
    assert.deepEqual(pointsNamed, header, `mt_columns names the points columns out of the header's order: ${pointsLine}`);
    // How to read past the CSVs' calibration lines, with the count Python writes.
    const calibrationLines = Number(io.match(/^CSV_CALIBRATION_LINES = (\d+)$/mu)[1]);
    assert.match(dictionary, new RegExp(`Each PREFIX CSV opens with three # lines: read it with skiprows=${calibrationLines} \\(pandas\\) or skip=${calibrationLines} \\(R\\)\\.`, 'u'));
    assert.equal(calibrationLines, 3, 'the dictionary says three # lines');
    // Each viewer file name a tool writes, and the tool that shows it.
    assert.match(dictionary, /The viewer file \(viewer\.json, or a name ending \.viewer\.json\) adds the movie frames for mt_export_viewer\./u);
    // Which detector is better, the TrackMate CSV, and two mtrack runs that share a name.
    assert.match(instructions, /Either against mtrack's or mt_synth's truth: mt_compare\./u);
    const input = (tool, name) => tools.find(entry => entry.name === tool).inputSchema.properties[name].description;
    assert.match(input('mt_kymograph', 'lines_yx'), /square-pixel grid after resampling/u);
    assert.match(input('mt_kymograph', 'z'), /Track mode: z and axes must match the result/u);
    assert.match(input('mt_regions', 'review_status'), /labels_path or roi_file/u);
    assert.match(input('mt_import_tracks', 'tracks_format'), /csv also reads TrackMate's spot table, as mt_export trackmate-csv writes it\./u);
    assert.match(input('mt_compare', 'label_a'), /Two runs of mtrack's own detectors both read mtrack: name each\./u);

    // S2-12: every flag mt_track sends Python reads back as one of mt_track's own arguments.
    const trackInputs = new Set(Object.keys(tools.find(tool => tool.name === 'mt_track').inputSchema.properties));
    const argv = modules.python.buildTrackArgv({
      moviePath: '/m.tif', outputPath: '/r.json', biologyJsonPath: '/b.json', viewerBundlePath: '/v.json', csvPrefix: '/c',
      pixelSizeUm: 0.1, frameIntervalS: 2, channel: 1, z: 'max', axes: 'TZYX', markerMode: 'comet', method: 'dog',
      coordinateSource: 'centroid', dynamicsProjection: 'pca', orientationSource: 'net_displacement', growthDirectionYX: [1, 0],
      pauseSpeedUmMin: 0.5, nSigmaPause: 2, minDisplacementUm: 0.5, minSegmentFrames: 3, maxInternalGapFrames: 2,
      penaltyScale: 2, linkMethod: 'lap_motion', background: 'gaussian', sigmaPx: 1.5, thresholdSnr: 5, maxDistancePx: 6,
      maxSpeedUmMin: 30, maxGapFrames: 2, minTrackLengthFrames: 5, assay: 'unknown', correctDrift: true, omitDetections: true,
      maxFrames: 10, firstFrame: 0, lastFrame: 9, detectionsPath: '/d.csv', detectorName: 'other', detectorVersion: '1',
      detectorCheckpoint: 'w', roi: [[0, 0, 5, 5]],
    });
    const end = argv.indexOf('--');
    const flags = [...new Set((end < 0 ? argv : argv.slice(0, end)).filter(token => /^--[a-z]/u.test(token)).map(token => token.split('=')[0].slice(2)))];
    assert(flags.length >= 30, `only ${flags.length} flags found: ${flags.join(' ')}`);
    for (const flag of flags.filter(flag => flag !== 'biology-json')) {
      const said = modules.replyText.toolArguments(`pass --${flag} 3.`);
      const name = /^pass ([a-z_]+(?: and [a-z_]+)?)=3\.$/u.exec(said)?.[1];
      assert(name !== undefined, `--${flag} became ${JSON.stringify(said)}`);
      for (const part of name.split(' and ')) assert(trackInputs.has(part), `--${flag} became ${part}, which mt_track does not take`);
    }
    assert.equal(modules.replyText.toolArguments('Axes: planes read as time; pass --axes ZYX if they are z slices.'), 'Axes: planes read as time; pass axes="ZYX" if they are z slices.');
    assert.equal(modules.replyText.toolArguments('use --correct-drift when the stage moved'), 'use correct_drift when the stage moved');
  });

  // K2b: the full output schema still checks every reply. A tool registered
  // through checkReplies lists only its top level, and a reply that breaks a
  // nested field is refused with the SDK's own error.
  const server = new McpServer({ name: 'probe', version: '0' });
  modules.toolList.checkReplies(server);
  const full = z.object({ schema: z.literal('probe.v1'), inner: z.object({ count: z.number().int() }).strict() }).strict();
  let reply = { schema: 'probe.v1', inner: { count: 3 } };
  server.registerTool('probe', { description: 'Use for a probe.', inputSchema: z.object({}).strict(), outputSchema: full },
    async () => ({ structuredContent: reply, content: [{ type: 'text', text: 'ok' }] }));
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  await server.connect(serverSide);
  const probe = new Client({ name: 'probe-client', version: '0' });
  await probe.connect(clientSide);
  try {
    const listed = (await probe.listTools()).tools[0];
    assert.deepEqual(Object.keys(listed.outputSchema.properties), ['schema', 'inner']);
    assert.equal(listed.outputSchema.properties.inner.type, 'object');
    assert.equal(JSON.stringify(listed.outputSchema.properties.inner).includes('count'), false, 'the listed schema carries a nested field');
    const good = await probe.callTool({ name: 'probe', arguments: {} });
    assert.notEqual(good.isError, true, JSON.stringify(good));
    assert.deepEqual(good.structuredContent, reply, 'the checked reply was changed');
    reply = { schema: 'probe.v1', inner: { count: 'three' } };
    const bad = await probe.callTool({ name: 'probe', arguments: {} });
    assert.equal(bad.isError, true, 'a reply breaking a nested field of the full schema was delivered');
    assert.match(bad.content[0].text, /Output validation error: Invalid structured content for tool probe: inner\.count/u);
  } finally {
    await probe.close();
    await server.close();
  }
  pass(`the assistant is handed short instructions naming registered tools, a ${listBytes}-byte tool list with top-level output schemas, and the full schemas still refuse a bad reply`);

  // K4: the region is said once in mt_track's reply.
  const scope = ['ANALYSIS REGION: every count and statistic below describes a region of interest covering 50% of the field (1 shape), not the whole field.'];
  const printed = 'Growth rate: 19.8 µm/min ±4%, usable (674 segments, 610 tracks).\nRegion: 1 shape(s), 50.0% of the field.\nNext: Compare cells and experiments with mt_stats_table.';
  const once = modules.trackReply.trackReplyText(printed, undefined, 'Files', scope);
  assert.equal((once.match(/50(?:\.0)?% of the field/gu) ?? []).length, 1, once);
  assert.doesNotMatch(once, /^Region: /mu, once);
  const external = modules.trackReply.trackReplyText(printed, undefined, 'Files', ['EXTERNAL DETECTOR: the detections were supplied by other from spots.csv (SHA-256 f6f47a94f9a0…); mtrack\'s own detector did not run.']);
  assert.doesNotMatch(external, /SHA-256|f6f47a94/u, 'the reply prints a checksum');
  const whole = modules.trackReply.trackReplyText(printed, undefined, 'Files', []);
  assert.match(whole, /^Region: 1 shape/mu, 'without the region sentence the command line\'s region line was dropped');
  // The plane line in fewer words, and a step line 1 already gives is not said again.
  // What `mtrack track` prints on plane 25 of the lattice light-sheet z-stack (the movie path shortened).
  const plane = modules.trackReply.trackReplyText([
    'Growth rate withheld (221 segments in 217 of 340 tracks). Comets are too close to follow and may leave this plane between frames; image faster (shorter frame interval).',
    'Z: plane 25 of 51 (planes count from 0); a comet leaving this plane ends its track there.',
    "Next: Image faster (shorter frame interval): the current detections leave no narrower linking distance to recommend; for each measurement's spread, run mtrack track /data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif --z=25 --orientation-source=net_displacement --verbose",
  ].join('\n'), undefined, 'Files', [], 'viewer.json');
  assert.match(plane, /^Z: plane 25 of 51, counted from 0\.$/mu, plane);
  assert.match(plane, /^Next: mt_export_viewer on viewer\.json \(below\) shows the tracks\.$/mu, plane);
  // When line 1 does not say a comet may leave the plane, the plane line says it: the same plane at --max-distance-px 6.
  const gate = modules.trackReply.trackReplyText([
    'Growth rate withheld (183 segments in 179 of 314 tracks). Steps between frames reach the 0.60 µm (6.00 px) linking distance: 95th percentile at 86% of it (bound 80%). Re-run with ≥ 0.90 µm (9.0 px).',
    'Z: plane 25 of 51 (planes count from 0); a comet leaving this plane ends its track there.',
  ].join('\n'), undefined, 'Files', []);
  assert.match(gate, /^Z: plane 25 of 51, counted from 0; leaving it ends a track\.$/mu, gate);
  // K4: a movie count shared by every biology row is said once.
  const single = modules.replyText.biologyBlock({ lines: ['Tracked growth lifetime: 8.0 s (1).', 'Comet density: 33.5 per 100 µm² (1).', 'Comet density usable with caveats: up to 41% of marks are noise.'], shown: 2 });
  assert.deepEqual(single, ['Values for this movie:', 'Tracked growth lifetime: 8.0 s.', 'Comet density: 33.5 per 100 µm².', 'Comet density usable with caveats: up to 41% of marks are noise.']);
  const six = modules.replyText.biologyBlock({ lines: ['Tracked growth lifetime: 8.0 s (6).', 'Comet density: 33.5 per 100 µm² (6).'], shown: 2 });
  assert.equal(six[0], 'Mean of movie values (6 movies):');
  const mixed = modules.replyText.biologyBlock({ lines: ['Tracked growth lifetime: 8.0 s (6).', 'Comet density: 33.5 per 100 µm² (5).'], shown: 2 });
  assert.deepEqual(mixed, ['Mean of movie values (movies in brackets):', 'Tracked growth lifetime: 8.0 s (6).', 'Comet density: 33.5 per 100 µm² (5).']);
  pass('mt_track states its region once and mt_stats_table says a shared movie count once');
}

/**
 * mt_compare on real runs of one simulated movie: mtrack's own detections, and
 * the same spots minus a fifth brought in as another detector's, scored against
 * the simulation's truth. The printed lines lead, the picture comes back as an
 * image, compare.json is structuredContent, and a refusal reads as its sentence.
 */
export async function testCompareTool({ withClient, scratch, pass }) {
  const { readFileSync, writeFileSync } = await import('node:fs');
  const { join } = await import('node:path');
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'compare-tool');
  await withClient({ MTRACK_PYTHON: python }, async client => {
    const tool = (await client.listTools()).tools.find(entry => entry.name === 'mt_compare');
    assert(tool, 'mt_compare is not registered');
    assert.match(tool.description, /^Use when the person asks whether another detector or another tool's tracks agree with mtrack's, or which detector is better\./u);
    const long = { timeout: 300_000 };
    const synth = await client.callTool({ name: 'mt_synth', arguments: { output_dir: join(directory, 'synth'), preset: 'easy', track: false } }, undefined, long);
    assert.notEqual(synth.isError, true, JSON.stringify(synth.content).slice(0, 600));
    const movie = join(directory, 'synth', 'movie.tif');
    const truth = join(directory, 'synth', 'groundtruth.json');
    const resultA = join(directory, 'mtrack.result.json');
    const own = await client.callTool({ name: 'mt_track', arguments: { movie_path: movie, output_path: resultA } }, undefined, long);
    assert.notEqual(own.isError, true, JSON.stringify(own.content).slice(0, 600));
    // Another detector: mtrack's spots with every fifth one left out.
    const spots = JSON.parse(readFileSync(resultA, 'utf8')).detections.filter((_, index) => index % 5 !== 0);
    const table = join(directory, 'nn-spots.csv');
    writeFileSync(table, ['frame,y_px,x_px', ...spots.map(spot => `${spot.frame},${spot.y_px},${spot.x_px}`)].join('\n') + '\n');
    const resultB = join(directory, 'nn.result.json');
    const other = await client.callTool({ name: 'mt_track', arguments: {
      movie_path: movie, detections_path: table, detector_name: 'nn', output_path: resultB,
    } }, undefined, long);
    assert.notEqual(other.isError, true, JSON.stringify(other.content).slice(0, 600));
    const call = args => client.callTool({ name: 'mt_compare', arguments: args }, undefined, long);
    const reply = await call({ result_a: resultA, result_b: resultB, truth_path: truth, match_px: 2, label_b: 'nn' });
    assert.notEqual(reply.isError, true, JSON.stringify(reply.content).slice(0, 600));
    const text = reply.content.find(part => part.type === 'text').text;
    assert.equal(reply.structuredContent.answer, text.split('\n')[0]);
    assert.match(text.split('\n')[0], /\bnn\b/u, 'the answer does not name the other detector');
    assert.doesNotMatch(text, /^(?:Wrote|Files:) /mu, 'the reply repeats the command\'s file line');
    // The spot counts restate line 1; they moved to compare.json, which the reply lists.
    assert.doesNotMatch(text, /^Spots within /mu, 'the reply prints the spot counts again');
    assert(text.split('\n').includes(reply.structuredContent.files.json), 'the reply does not list compare.json');
    assert(JSON.parse(readFileSync(reply.structuredContent.files.json, 'utf8')).lines.some(line => /^Spots within [\d.]+ px: \d+ in both, /u.test(line)), 'compare.json lost the spot counts');
    const image = reply.content.find(part => part.type === 'image');
    assert.equal(image?.mimeType, 'image/png', 'the picture is not returned as an image');
    assert(text.includes(reply.structuredContent.files.picture), 'the picture path is not in the text');
    const refusal = await call({ result_a: resultA, result_b: truth });
    assert.equal(refusal.isError, true);
    assert.doesNotMatch(refusal.content[0].text, /^error: |Traceback/u, refusal.content[0].text);
  });
  pass('mt_compare on real runs leads with the line mtrack compare prints, returns its picture as an image, and relays a refusal as its sentence');
}

/** mt_synth with track false says, last, how to score another detector on the movie it made. */
export async function testSynthForAnotherDetector({ withClient, scratch, pass }) {
  const { join } = await import('node:path');
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'synth-for-detector');
  await withClient({ MTRACK_PYTHON: python }, async client => {
    const reply = await client.callTool({ name: 'mt_synth', arguments: { output_dir: directory, track: false } }, undefined, { timeout: 300_000 });
    assert.notEqual(reply.isError, true, JSON.stringify(reply.content).slice(0, 600));
    const text = reply.content[0].text;
    const last = text.split('\n\nFiles\n')[0].split('\n').at(-1);
    assert.equal(last, `Next, to test another detector: track its spots on ${join(directory, 'movie.tif')} with mt_track (detections_path), and the movie alone; then run mt_compare on both with ${join(directory, 'groundtruth.json')}.`, text);
  });
  pass('mt_synth without tracking ends by saying how to score another detector on its movie with mt_compare');
}

/** A refusal the command line makes on purpose (exit 2, "error: ...") is the whole reply, in argument names. */
export async function testPythonRefusalIsTheReply({ withClient, scratch, pass }) {
  const { mkdirSync, writeFileSync } = await import('node:fs');
  const { join } = await import('node:path');
  const directory = join(scratch, 'python-refusal');
  mkdirSync(directory, { recursive: true });
  const movie = join(directory, 'stack.tif');
  writeFileSync(movie, Buffer.alloc(64, 1));
  const stub = join(directory, 'python-stub');
  writeFileSync(stub, `#!${process.execPath}
process.stderr.write('usage: mtrack track MOVIE\\nerror: No z plane 99: this file has 51, counted from 0. Choose z plane 0 to 50, or pass --z max to merge them.\\n');
process.exit(2);
`, { mode: 0o755 });
  await withClient({ MTRACK_PYTHON: stub }, async client => {
    const reply = await client.callTool({ name: 'mt_track', arguments: { movie_path: movie, z: 99, output_path: join(directory, 'r.json') } });
    assert.equal(reply.isError, true);
    assert.equal(reply.content[0].text, 'No z plane 99: this file has 51, counted from 0. Choose z plane 0 to 50, or pass z="max" to merge them.');
  });
  pass('a refusal mtrack makes on purpose is the whole reply, with its flags as argument names');
}

/** Each `mt_name(...)` written in a text, with the argument names inside its brackets. */
export function writtenCalls(text) {
  const calls = [];
  for (const match of text.matchAll(/\b(mt_[a-z_]+)\(/gu)) {
    let depth = 0;
    let end = match.index + match[0].length;
    for (; end < text.length; end += 1) {
      const character = text[end];
      if ('([{'.includes(character)) depth += 1;
      else if (')]}'.includes(character)) { if (depth === 0) break; depth -= 1; }
    }
    const inside = text.slice(match.index + match[0].length, end);
    const pieces = [];
    let level = 0;
    let piece = '';
    for (const character of inside) {
      if ('([{'.includes(character)) level += 1;
      if (')]}'.includes(character)) level -= 1;
      if (character === ',' && level === 0) { pieces.push(piece); piece = ''; } else piece += character;
    }
    pieces.push(piece);
    const args = pieces.map(entry => entry.trim().match(/^([a-z_][a-z0-9_]*)\s*(?:=|$)/u)?.[1]).filter(Boolean);
    calls.push({ tool: match[1], args, text: `${match[1]}(${inside})` });
  }
  return calls;
}

/**
 * The skill and the server instructions route an assistant by tool calls: every
 * mt_* name they write is a registered tool, and every argument written inside a
 * call's brackets is an input of that tool.
 */
export async function testSkillCallsAreRealInputs({ withClient, repositoryRoot, pass }) {
  const { readFileSync } = await import('node:fs');
  const { join } = await import('node:path');
  const skill = readFileSync(join(repositoryRoot, 'skills/microtubule-tracking/SKILL.md'), 'utf8');
  await withClient({}, async client => {
    const { tools } = await client.listTools();
    const inputs = new Map(tools.map(tool => [tool.name, new Set(Object.keys(tool.inputSchema.properties ?? {}))]));
    const problems = [];
    for (const [where, text] of [['skill', skill], ['instructions', client.getInstructions() ?? '']]) {
      for (const name of new Set(text.match(/\bmt_[a-z_]+\b/gu) ?? [])) {
        if (!inputs.has(name)) problems.push(`${where} names ${name}, which is not registered`);
      }
      for (const call of writtenCalls(text)) {
        for (const arg of call.args) {
          if (inputs.has(call.tool) && !inputs.get(call.tool).has(arg)) problems.push(`${where}: ${call.text} passes ${arg}, not an input of ${call.tool}`);
        }
      }
    }
    assert.deepEqual(problems, [], problems.join('\n'));
  });
  pass('every tool the skill and the server instructions name is registered, and every argument they write is one of its inputs');
}
