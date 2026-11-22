import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';

/** Current Python output, real stdio calls, no downloads or listener sockets. */
export async function testConnectorCorrections({ modules, withClient, scratch, repositoryRoot, pass }) {
  const directory = join(scratch, 'connector-corrections');
  mkdirSync(directory);
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'MTRACK_PYTHON must name the development interpreter');
  const runPython = code => {
    const run = spawnSync(python, ['-c', code, directory], {
      encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') },
    });
    assert.equal(run.status, 0, run.stderr);
    return run;
  };
  runPython(`
import json, sys
from pathlib import Path
import numpy as np, tifffile
from mtrack.cli import track
from mtrack.io import write_result, write_csv
from mtrack.table import stats_table
from mtrack.viewer import write_bundle
p=Path(sys.argv[1]); y,x=np.mgrid[:48,:76]
a=np.random.default_rng(91).normal(100,1,(16,3,48,76)).astype('float32')
for t in range(16):
 for z in range(3):
  for cy,cx in [(10,8),(25,12),(38,19)]:
   a[t,z]+=60*np.exp(-((y-cy)**2+(x-cx-t)**2)/(2*1.2**2))
stamps=[t+z*0.04 for t in range(16) for z in range(3)]
tifffile.imwrite(p/'movie.ome.tif',a,ome=True,metadata={'axes':'TZYX','PhysicalSizeX':0.17,'PhysicalSizeXUnit':'µm','PhysicalSizeY':0.17,'PhysicalSizeYUnit':'µm','TimeIncrement':1.,'Plane':{'DeltaT':stamps,'DeltaTUnit':['s']*len(stamps)}})
results=[]
for z,name in [('middle','plane'),('max','projection')]:
 r=track(p/'movie.ome.tif',z=z,threshold_snr=5,sigma_px=1.2,max_distance_px=4,keep_movie=True)
 write_result(r,p/f'{name}.json');write_csv(r,p/name);write_bundle(r,p/f'{name}.viewer.json')
 results.append(p/f'{name}.json')
(p/'table.json').write_text(json.dumps(stats_table(results,labels=['Plane','Projection'],groups=['control','treatment'])))
`);
  const resultPath = join(directory, 'plane.json');
  const projectionPath = join(directory, 'projection.json');
  const raw = JSON.parse(readFileSync(resultPath, 'utf8'));
  const cases = {
    current_table_schema: async () => {
      const table = JSON.parse(readFileSync(join(directory, 'table.json'), 'utf8'));
      const parsed = modules.contracts.mtrackTableDocumentSchema.parse(table);
      for (let i = 0; i < 2; i++) assert.deepEqual(parsed.movies[i], table.movies[i]);
      assert.equal(parsed.movies[0].z_reduction, 'middle');
      assert.equal(parsed.movies[1].z_reduction, 'max');
      assert.equal(parsed.movies[0].linking_distance_source, 'user');
      assert.equal(parsed.movies[0].max_speed_um_min, null);
      assert.equal(modules.contracts.mtrackTableDocumentSchema.safeParse({ ...table, movies: [{ ...table.movies[0], invented_field: 1 }] }).success, false);
    },
    matplotlib_declared: async () => {
      // mtrack regions and mtrack compare draw on every call, so a plain install must bring matplotlib.
      const source = readFileSync(join(repositoryRoot, 'scripts/wheel_smoke.py'), 'utf8');
      assert.match(source, /IMPORT_PROVIDERS = \{[^}]*"matplotlib": "matplotlib"/u);
      assert.doesNotMatch(source, /OPTIONAL_THIRD_PARTY_IMPORTS = frozenset\([^)]*"matplotlib"/u);
    },
    conditions_plot: async () => withClient({ MTRACK_PYTHON: python }, async client => {
      const plot = join(directory, 'conditions.png');
      const reply = await client.callTool({ name: 'mt_stats_table', arguments: {
        result_paths: [resultPath, projectionPath], labels: ['Plane', 'Projection'], groups: ['control', 'treatment'],
        output_prefix: join(directory, 'conditions'), plot_path: plot,
      } });
      assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
      assert.equal(reply.structuredContent.files.plot, plot);
      assert.equal(readFileSync(plot).subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
      assert(statSync(plot).size > 1000);
      const foreign = join(directory, 'foreign.svg');
      writeFileSync(foreign, '<svg>private figure</svg>');
      const refused = await client.callTool({ name: 'mt_stats_table', arguments: {
        result_paths: [resultPath], output_prefix: join(directory, 'foreign-table'), plot_path: foreign, overwrite: true,
      } });
      assert.equal(refused.isError, true);
      assert.equal(readFileSync(foreign, 'utf8'), '<svg>private figure</svg>');
      assert.equal(existsSync(join(directory, 'foreign-table_table.json')), false);
      assert.match(refused.content[0].text, /Use a new plot_path/u);
      assert.doesNotMatch(refused.content[0].text, /Pass overwrite: true/u);
    }),
    csv_status_columns_and_legacy: async () => withClient({ MTRACK_PYTHON: python }, async client => {
      const viewed = await client.callTool({ name: 'mt_view', arguments: { result_path: resultPath } });
      assert.notEqual(viewed.isError, true, JSON.stringify(viewed.content));
      const bundleId = viewed.structuredContent.bundle.id;
      // Python's CSVs open with three calibration comment lines; the table follows.
      const csvTable = text => { const rows = text.trimEnd().split('\n'); return rows[0].startsWith('# mtrack calibration:') ? rows.slice(3) : rows; };
      const tracks = csvTable(readFileSync(join(directory, 'plane_tracks.csv'), 'utf8'));
      const segments = csvTable(readFileSync(join(directory, 'plane_segments.csv'), 'utf8'));
      assert(tracks[0].endsWith(',track_review_status,growth_rate_status'));
      // The segments CSV adds whether each segment enters the growth rate, then
      // each phase's middle and its distance from the cell body.
      assert(segments[0].endsWith(',track_review_status,growth_rate_status,counts_for_growth_rate,mid_y_um,mid_x_um,distance_from_body_um'));
      const tableRows = tracks.join('\n') + '\n';
      const trackHeader = tracks[0].split(',');
      const qcIndex = trackHeader.indexOf('path_speed_qc_status');
      const curated = tracks.map((row, i) => {
        const cells = row.split(','); cells.splice(qcIndex, 0, i ? cells[trackHeader.indexOf('track_review_status')] : 'status'); return cells.join(',');
      });
      // The viewer's segments save (exports.js): the pipeline columns up to
      // counts_for_growth_rate (not the middle and distance), then status and export_scope.
      const reviewIndex = segments[0].split(',').indexOf('track_review_status');
      const viewerEnd = segments[0].split(',').indexOf('counts_for_growth_rate') + 1;
      const scopedSegments = segments.map((row, i) => {
        const cells = row.split(',').slice(0, viewerEnd); cells.push(...(i ? [cells[reviewIndex], 'all'] : ['status', 'export_scope'])); return cells.join(',');
      });
      for (const [kind, rows, scope] of [['tracks_table_csv', tableRows.split('\n').filter(Boolean)], ['tracks_csv', curated], ['tracks_csv', curated.map((row, i) => `${row},${i ? 'all' : 'export_scope'}`), 'all'], ['tracks_csv', curated.map((row, i) => { const cells = row.split(','); cells.splice(cells.length - 2, 0, i ? 'all' : 'export_scope'); return cells.join(','); }), 'all'], ['segments_csv', scopedSegments, 'all']]) {
        for (const legacy of [false, true]) {
          const keep = rows[0].split(',').map((name, i) => ['track_review_status', 'growth_rate_status'].includes(name) ? -1 : i).filter(i => i >= 0);
          const data = legacy ? rows.map(row => { const cells = row.split(','); return keep.map(i => cells[i]).join(','); }) : rows;
          const reply = await client.callTool({ name: 'mt_save_curation', arguments: { bundle_id: bundleId, kind, ...(scope ? { scope } : {}), text: data.join('\n') + '\n' } });
          assert.notEqual(reply.isError, true, `${kind}, legacy=${legacy}: ${JSON.stringify(reply.content)}`);
        }
      }
      const bad = tableRows.replace(/,(?:usable(?:_with_caveats)?|withheld)\n/u, ',private-bad-status\n');
      assert.notEqual(bad, tableRows);
      const refused = await client.callTool({ name: 'mt_save_curation', arguments: { bundle_id: bundleId, kind: 'tracks_table_csv', text: bad } });
      assert.equal(refused.isError, true);
      // Real current and old pipeline CSVs remain replaceable on a second run.
      for (const legacy of [false, true]) {
        const prefix = join(directory, `replace-${legacy}`);
        for (const kind of ['tracks', 'points', 'segments']) {
          let text = readFileSync(join(directory, `plane_${kind}.csv`), 'utf8');
          // An old pipeline CSV: no status columns (and, for segments, no counts_for_growth_rate or position columns).
          if (legacy && kind !== 'points') text = csvTable(text).map(row => row.split(',').slice(0, kind === 'segments' ? -6 : -2).join(',')).join('\n') + '\n';
          writeFileSync(`${prefix}_${kind}.csv`, text);
        }
        const reply = await client.callTool({ name: 'mt_track', arguments: { movie_path: join(directory, 'movie.ome.tif'), z: 'middle', output_path: `${prefix}.json`, csv_prefix: prefix, overwrite: true, threshold_snr: 5, max_distance_px: 4 } });
        assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
      }
    }),
    plane_zero_replay: async () => {
      runPython(`
import sys, numpy as np, tifffile
from pathlib import Path
from mtrack.cli import track
from mtrack.app_tools import curated_movie
p=Path(sys.argv[1])/'plane-zero.ome.tif'
a=np.zeros((8,2,12,14),dtype='float32');a[:,1]=99
tifffile.imwrite(p,a,ome=True,metadata={'axes':'TZYX'})
r=track(p,z=0,pixel_size_um=.1,frame_interval_s=1,threshold_snr=100,background='none',denoise='none',bleach='none')
assert r.params['load']['source_z_index']==0
assert np.array_equal(curated_movie(r,str(p)).frames,a[:,0]), 'plane 0 was replayed as a maximum projection'
`);
    },
    current_result_and_next_steps: async () => {
      const projection = JSON.parse(readFileSync(projectionPath, 'utf8'));
      assert.equal(raw.params.load.source_z_index, 1);
      assert.equal(projection.params.load.frame_interval_verification.volume_span_s.length, 16);
      assert(projection.qc.flags.some(flag => flag.code === 'z_projection_2d'));
      assert('growth_rate_contains_unresolved_reversals' in raw.summary.dynamics.phase_sampling_resolution);
      for (const path of [resultPath, projectionPath]) {
        const summary = modules.document.projectDocument(modules.document.readMtrackDocument(path));
        assert.deepEqual(summary.qc.trust, JSON.parse(readFileSync(path, 'utf8')).qc.trust);
        const lines = modules.text.summaryText(summary, { includeCaveats: true }).split('\n');
        assert.equal(lines[1], modules.text.appNextStep(summary.qc.trust.growth_rate.next_step));
        assert.equal(lines[lines.indexOf(summary.qc.trust.event_rates.line) + 1], modules.text.appNextStep(summary.qc.trust.event_rates.next_step));
      }
    },
    progress: async () => {
      const stub = join(directory, 'slow-python');
      writeFileSync(stub, `#!${process.execPath}\nsetTimeout(() => process.exit(1), 13000);\n`, { mode: 0o755 });
      await withClient({ MTRACK_PYTHON: stub }, async client => {
        const progress = [];
        const reply = await client.callTool({ name: 'mt_track', arguments: { movie_path: join(directory, 'movie.ome.tif'), output_path: join(directory, 'slow.json') } }, undefined,
          { timeout: 12000, maxTotalTimeout: 20000, resetTimeoutOnProgress: true, onprogress: item => progress.push(item) });
        assert.equal(reply.isError, true);
        assert(progress.length >= 2, JSON.stringify(progress));
        assert(progress[1].progress > progress[0].progress);
      });
    },
    dictionary: async () => withClient({}, async client => {
      const resources = await client.listResources();
      assert(resources.resources.some(resource => resource.uri === 'mtrack://reading-result-files'));
      const resource = await client.readResource({ uri: 'mtrack://reading-result-files' });
      const text = resource.contents[0].text;
      assert(text.split(/\s+/u).length < 250, `${text.split(/\s+/u).length} words`);
      for (const term of ['result.json', 'PREFIX_tracks.csv', 'PREFIX_segments.csv', 'PREFIX_points.csv', 'µm/min', 'track_review_status=rejected', 'growth_rate_status=withheld', 'not_measured', 'censored', 'gap=True']) assert(text.includes(term), term);
    }),
    evidence_based_comparison: async () => withClient({}, async client => {
      const tool = (await client.listTools()).tools.find(tool => tool.name === 'mt_track');
      const description = tool.inputSchema.properties.max_distance_px.description;
      assert.doesNotMatch(description, /tune it until a flag clears/u);
      assert.match(description, /its trust line names the distance to try/u);
      assert(tool.description.length < 900);
      assert.match(tool.description, /past 45 s replies "Still running": send the same call again/u);
    }),
    private_review_cells: async () => withClient({}, async client => {
      const sheet = join(directory, 'bad-sheet.json');
      writeFileSync(sheet, JSON.stringify({ schema: 'mtrack.gallery.triage.v1', items: [{ reviewer_mark: 'PRIVATE-SENTINEL-42' }] }));
      const reply = await client.callTool({ name: 'mt_read_review_sheet', arguments: { path: sheet } });
      assert.equal(reply.isError, true);
      assert(!JSON.stringify(reply).includes('PRIVATE-SENTINEL-42'));
      assert.match(reply.content[0].text, /items\[0\]\.reviewer_mark.*keep, needs_fix, exclude or null/u);
      writeFileSync(sheet, JSON.stringify({ schema: 'mtrack.private_sentinel_42', items: [] }));
      const wrongSchema = await client.callTool({ name: 'mt_read_review_sheet', arguments: { path: sheet } });
      assert.equal(wrongSchema.isError, true);
      assert(!JSON.stringify(wrongSchema).includes('private_sentinel_42'));
    }),
    bundle_cases: async () => withClient({}, async client => {
      const tool = (await client.listTools()).tools.find(tool => tool.name === 'mt_track');
      assert.match(tool.inputSchema.properties.viewer_bundle_path.description, /carries the frames\. Needed to show tracks over the movie when you also give output_path/u);
    }),
    complete_facts: async () => {
      const bounded = modules.text.boundedLines(['Growth rate withheld: full reason.', 'x'.repeat(500), 'Another complete fact.'], 200);
      assert(bounded.includes('Growth rate withheld: full reason.'));
      assert(bounded.includes('Another complete fact.'));
      assert(!bounded.includes('xxxx'));
      assert.match(bounded, /complete lines omitted/u);
      assert(bounded.length <= 200);
      await withClient({}, async client => {
        const sheet = join(directory, 'long-sheet.json');
        writeFileSync(sheet, JSON.stringify({ schema: 'mtrack.gallery.triage.v1', items: Array.from({ length: 200 }, (_, i) => ({ item_id: `movie-${i}`, label: `Cell ${i}`, reviewer_mark: 'needs_fix', reviewer_note: `BEGIN-${i}: ${'Check the merge at frame 12. '.repeat(12)}END-${i}.` })) }));
        const reply = await client.callTool({ name: 'mt_read_review_sheet', arguments: { path: sheet } });
        assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
        const text = reply.content[0].text;
        assert(text.length <= 12000);
        assert.match(text, /complete lines omitted.*review rows omitted/u);
        for (const line of text.split('\n').filter(line => line.startsWith('- movie-'))) {
          const index = /BEGIN-(\d+):/u.exec(line)[1];
          assert(line.includes(`END-${index}.`), line);
        }
      });
      const stub = join(directory, 'write-then-fail');
      writeFileSync(stub, `#!${process.execPath}\nconst fs=require('node:fs');const args=process.argv.slice(2);fs.copyFileSync(${JSON.stringify(resultPath)},args[args.indexOf('--output')+1]);process.stderr.write(Array.from({length:100},(_,i)=>'diagnostic '+i+' complete.\\n').join(''));process.exit(1);\n`, { mode: 0o755 });
      await withClient({ MTRACK_PYTHON: stub }, async client => {
        const reply = await client.callTool({ name: 'mt_track', arguments: { movie_path: join(directory, 'movie.ome.tif'), z: 'middle', output_path: join(directory, 'salvaged.json') } });
        assert.equal(reply.isError, true);
        const text = reply.content[0].text;
        assert(text.startsWith(raw.qc.trust.growth_rate.line));
        assert(text.includes(raw.qc.trust.event_rates.line));
        assert(text.length <= 4000);
        // The failure in one line, its last message only; the stderr tail stays in structuredContent.
        assert.match(text, /\nTracking failed \(exit 1\): diagnostic 99 complete\.\nIt had already saved the result above; treat its numbers as unchecked until the error is understood\.\n\nFiles\n/u, text);
        assert.doesNotMatch(text, /diagnostic 98 complete/u, 'the reply still dumps the stderr tail');
        assert.match(reply.structuredContent.stderrTail, /diagnostic 98 complete/u);
      });
    },
    calibration_run_count: async () => withClient({}, async client => {
      const tool = (await client.listTools()).tools.find(tool => tool.name === 'mt_synth');
      assert.match(tool.inputSchema.properties.strip_calibration.description, /three further tracking runs \(four total\)/u);
    }),
    z_recovery: async () => withClient({}, async client => {
      const reply = await client.callTool({ name: 'mt_track', arguments: { movie_path: join(directory, 'movie.ome.tif'), z: 'each' } });
      assert.equal(reply.isError, true);
      assert.match(reply.content[0].text, /max, mean, middle.*integer plane.*one mt_track call per plane/u);
    }),
    readable_tracking_replies: async () => withClient({ MTRACK_PYTHON: python }, async client => {
      for (const name of ['mt_summarize', 'mt_view', 'mt_methods', 'mt_open_movie']) {
        const reply = await client.callTool({ name, arguments: name === 'mt_open_movie' ? { path: resultPath } : { result_path: resultPath } });
        assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
        const text = reply.content[0].text;
        if (name === 'mt_summarize' || name === 'mt_view' || name === 'mt_open_movie') {
          // The growth line as mt_track words it (after the viewer's receipt), and any comet rate with its limit.
          assert.match(text.split('\n')[name === 'mt_summarize' ? 0 : 1], /^Growth rate[ :]/u, name);
          assert(/not (?:a )?catastrophe frequency/u.test(text) || !/^Comet disappearance rate: \d/mu.test(text), `${name} must retain the measurement limit`);
        } else if (name === 'mt_methods') {
          // mt_methods replies with the paragraph the caller asked for.
          assert(text.startsWith(reply.structuredContent.paragraph.slice(0, 40)), name);
        } else {
          assert(text.startsWith(raw.qc.trust.growth_rate.line), name);
        }
        assert.doesNotMatch(text, /--[a-z]/u, name);
        const files = text.split('\nFiles\n')[1].trim().split('\n');
        assert(files.every(isAbsolute), name);
        for (const path of files) assert.equal(text.split(path).length - 1, 1, name);
      }
      const table = await client.callTool({ name: 'mt_stats_table', arguments: { result_paths: [resultPath], labels: ['Plane'], output_prefix: join(directory, 'readable-table') } });
      assert.notEqual(table.isError, true, JSON.stringify(table.content));
      // Three comets give three growth segments, under the 12-segment floor.
      assert.match(table.content[0].text.split('\n')[0], /^Plane: (?:[\d.]+ µm\/min(?: ±[\d.]+%)?, usable|growth rate withheld)/u);
      assert(table.content[0].text.includes('\nFiles\n'));
    }),
    curated_reply_files: async () => withClient({ MTRACK_PYTHON: python }, async client => {
      const log = join(directory, 'readable-edits.json');
      const added = await client.callTool({ name: 'mt_curation_add_ops', arguments: { result_path: resultPath, output_path: log, author_name: 'Regression reviewer', operations: [{ op: 'verify_track', track_id: raw.tracks[0].id }] } });
      assert.notEqual(added.isError, true, JSON.stringify(added.content));
      const output = join(directory, 'readable-curated.json');
      const reply = await client.callTool({ name: 'mt_apply_curation', arguments: { result_path: resultPath, curation_path: log, output_path: output, csv_prefix: join(directory, 'readable-curated') } });
      assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
      const text = reply.content[0].text;
      assert.match(text, /^Growth rate[ :]/u);
      assert.doesNotMatch(text, /--[a-z]/u);
      // The detail comes from mt_summarize, not from opening the summary file.
      assert.match(text, /^Next: [^\n]*detail: mt_summarize on readable-curated\.json\.$/mu, text);
      assert((text.split('\nFiles\n')[0].match(/\S+/gu) ?? []).length <= 60, text);
      const files = text.split('\nFiles\n')[1].split('\n');
      // The summary file first, then the curated result and its three tables.
      assert.equal(files.length, 5);
      assert.equal(files[0], `${output.replace(/\.json$/u, '')}.summary.txt`);
      for (const path of files) { assert(isAbsolute(path)); assert(existsSync(path)); assert.equal(text.split(path).length - 1, 1); }
    }),
    synth_reply_and_cli: async () => withClient({ MTRACK_PYTHON: python }, async client => {
      const output = join(directory, 'synth');
      const reply = await client.callTool({ name: 'mt_synth', arguments: { output_dir: output, preset: 'easy', n_microtubules: 3 } });
      assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
      const text = reply.content[0].text;
      assert.match(text.split('\n')[0], /^Growth rate(?:: \d+\.\d µm\/min| withheld| not measured)/u);
      // Line 1 sets the measured rate beside the simulated truth.
      assert.match(text.split('\n')[0], /the simulated truth is (?:\d+\.\d µm\/min|unavailable)/iu);
      // Calibration is named only when an axis does not come from the file's metadata.
      assert.doesNotMatch(text, /Calibration: [^\n]*\(metadata\)[^\n]*\(metadata\)/u);
      assert.doesNotMatch(text, /--[a-z]|run mtrack|mtrack track|QC flag codes:/u);
      const paths = text.split('\nFiles\n')[1].split('\n');
      assert(paths.every(isAbsolute)); assert.equal(new Set(paths).size, paths.length);
      for (const path of paths) assert.equal(text.split(path).length - 1, 1, path);
      // Flag codes stay in structuredContent.qcFlags.
      for (const flag of reply.structuredContent.qcFlags) assert(!text.includes(flag.code), flag.code);
      // The terminal keeps its own report (the recovered-against-truth table and
      // command-line options); it must never name a connector tool.
      const actual = spawnSync(python, ['-m', 'mtrack', 'synth', '--preset', 'easy', '--n-microtubules', '3', '--output-dir', join(directory, 'cli-synth'), '--html', join(directory, 'cli-synth.html')], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
      assert.equal(actual.status, 0, actual.stderr);
      assert.doesNotMatch(actual.stdout, /\bmt_[a-z]|offline viewer/u);
      assert.match(actual.stdout, /GROWTH RATE µm\/min/u);
      assert.equal(actual.stdout.split(join(directory, 'cli-synth.html')).length - 1, 1);
      assert(existsSync(join(directory, 'cli-synth.html')));
    }),
    viewer_file_delivery: async () => withClient({}, async client => {
      const page = join(directory, 'viewer.html');
      const reply = await client.callTool({ name: 'mt_export_viewer', arguments: { result_path: join(directory, 'plane.viewer.json'), html_output_path: page } });
      assert.notEqual(reply.isError, true, JSON.stringify(reply.content));
      assert.equal(reply.structuredContent.delivery, 'file');
      assert.equal(reply.structuredContent.outputPath, page);
      assert.deepEqual(Object.keys(reply.structuredContent).sort(), ['bytes', 'delivery', 'outputPath', 'schema']);
      assert.equal(reply.structuredContent.bytes, statSync(page).size);
      assert.equal(reply.content.length, 1);
      assert(reply.content[0].text.length < 2500);
      assert(!JSON.stringify(reply.content).includes('<!doctype'));
      const again = await client.callTool({ name: 'mt_export_viewer', arguments: { result_path: join(directory, 'plane.viewer.json'), html_output_path: page } });
      assert.equal(again.isError, true);
      assert.match(again.content[0].text, /Use a new html_output_path/u);
      assert.doesNotMatch(again.content[0].text, /Pass overwrite: true/u);
      // Without html_output_path the page still goes to a file, named in the reply, never inside it.
      const managed = await client.callTool({ name: 'mt_export_viewer', arguments: { result_path: join(directory, 'plane.viewer.json') } });
      assert.notEqual(managed.isError, true, JSON.stringify(managed.content));
      assert.equal(managed.structuredContent.delivery, 'file');
      assert.equal(managed.content.length, 1);
      assert(!JSON.stringify(managed.content).includes('<!doctype'));
      assert.equal(managed.structuredContent.bytes, statSync(managed.structuredContent.outputPath).size);
      assert.match(managed.content[0].text, /\n\nFiles\n(.+\n)*.+\.html$/u);
      assert(managed.content[0].text.endsWith(managed.structuredContent.outputPath));
      const unrelated = join(directory, 'notes.html'); writeFileSync(unrelated, '<!doctype html><title>notes</title>');
      const refused = await client.callTool({ name: 'mt_export_viewer', arguments: { result_path: resultPath, html_output_path: unrelated } });
      assert.equal(refused.isError, true); assert.equal(readFileSync(unrelated, 'utf8'), '<!doctype html><title>notes</title>');
    }),
  };
  let failures = 0;
  for (const [name, run] of Object.entries(cases)) {
    try { await run(); pass(name); }
    catch (error) { failures += 1; process.stderr.write(`FAIL ${name}: ${error.stack ?? error}\n`); }
  }
  assert.equal(failures, 0, `${failures} connector correction groups failed`);
}
