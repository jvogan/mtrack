import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { ABOVE_FILES_LIMIT, textAboveFiles, wordsAboveFiles } from './lib/reply-budget.mjs';

/** Words a person reads: tokens with a letter, paths left out. */
const readWords = text => text.split(/\s+/u).filter(token => /\p{L}/u.test(token) && !token.startsWith('/')).length;

/**
 * mt_import_tracks and mt_export over stdio and real Python, on a simulated
 * movie whose true tracks stand in for another tool's. The import answers
 * first in under 120 words, names its comparison rule, checks the points
 * against mtrack's own comets, and refuses swapped axes; the export writes a
 * file napari reads and never replaces one.
 */
export async function testInteropTools({ withClient, scratch, repositoryRoot, pass }) {
  const python = process.env.MTRACK_PYTHON;
  assert(python, 'set MTRACK_PYTHON to the development interpreter');
  const directory = join(scratch, 'interop-tools');
  mkdirSync(directory, { recursive: true });
  const made = spawnSync(python, ['-c', [
    'import sys, pandas as pd, tifffile',
    'from mtrack import synth',
    'movie, truth = synth.simulate_preset("easy", n_frames=100)',
    'tifffile.imwrite(sys.argv[1] + "/movie.tif", movie.frames, imagej=True, resolution=(1/0.107, 1/0.107), metadata={"axes": "TYX", "unit": "um", "finterval": 2.0})',
    'pts = truth.points[["track_id", "frame", "y_px", "x_px"]]',
    'pts.to_csv(sys.argv[1] + "/tracks.csv", index=False)',
    'pts.rename(columns={"y_px": "x_px", "x_px": "y_px"}).to_csv(sys.argv[1] + "/swapped.csv", index=False)',
  ].join('\n'), directory], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
  assert.equal(made.status, 0, made.stderr);
  const movie = join(directory, 'movie.tif');

  await withClient({ MTRACK_PYTHON: python, MTRACK_DATA_HOME: join(directory, 'data') }, async client => {
    const { tools } = await client.listTools();
    for (const name of ['mt_import_tracks', 'mt_export']) {
      const tool = tools.find(entry => entry.name === name);
      assert(tool?.outputSchema, `${name} must declare its report schema`);
      assert.equal(tool.annotations?.openWorldHint, false);
    }

    const call = args => client.callTool({ name: 'mt_import_tracks', arguments: args }, undefined, { timeout: 600_000 });
    const imported = await call({ movie_path: movie, tracks_path: join(directory, 'tracks.csv'), tracker_name: 'TrackMate', compare: true });
    assert.notEqual(imported.isError, true, JSON.stringify(imported.content).slice(0, 800));
    const text = imported.content[0].text;
    writeFileSync(join(directory, 'import-reply.txt'), text);
    // The answer, both rates, the comet check and one next step, in at most 60 words above the files.
    assert.match(text, /^Growth rate from the TrackMate tracks: \d+\.\d µm\/min(?: ±\d+%)?, usable with caveats \(\d+ segments(?:, \d+| in \d+ of \d+) tracks\)\. Detection and linking unchecked by mtrack(?:: expected error unknown)?\.\n/u, text);
    assert.match(text, /\nmtrack's own run: \d+\.\d µm\/min, usable(?: with caveats)?; difference [+-]\d+\.\d µm\/min \([+-]\d+\.\d%\)\.\n/u);
    // The radius is named: mt_compare matches spots at its own distance and gives another share.
    assert.match(text, /\nCoverage within 2 px: \d+% of mtrack's comets(?:; \d+ of \d+ points miss them)?\.\n/u, text);
    assert.match(text, /\nNext: run mt_compare on \/\S+ and \/\S+\.\n\nFiles\n\/\S+\/summary\.txt\n/u, text);
    assert(wordsAboveFiles(text) <= ABOVE_FILES_LIMIT, `the import reply is ${wordsAboveFiles(text)} words above its files`);
    for (const sentence of textAboveFiles(text).split(/(?<=\.)\s+/u)) {
      assert(sentence.split(/\s+/u).filter(Boolean).length <= 20, `a sentence over 20 words: ${sentence}`);
    }
    // Every sentence that left the reply is in the summary file it lists first.
    const summary = readFileSync(text.split('\n').find(line => line.endsWith('/summary.txt')), 'utf8');
    assert.match(summary, /^Growth rate from the TrackMate tracks: [^\n]*; the imported tracks carry no detection or linking record for mtrack to check(?:; expected error unknown)?\.\n/u, summary);
    assert.match(summary, /\nmtrack's own run: \d+\.\d µm\/min, usable(?: with caveats)?; difference [+-]\d+\.\d µm\/min \([+-]\d+\.\d%\)\.\n/u);
    assert.match(summary, /\nTrack match: \d+ of \d+ imported tracks pair with one of mtrack's \d+ \(paired one to one by the ISBI 2012 track rule, within 5 px\)(?:; \d+ shorter than 5 frames were left out)?\.\n/u);
    assert.match(summary, /\nCoverage: the tracks hold \d+% of the comets mtrack finds \(\d+ of \d+\); (?:every tracked point away from the edge lies on a comet|\d+ of \d+ tracked points away from the edge lie on no comet) \(within 2 px\)\.\n/u);
    assert.match(summary, /\nCrowding: \d+% of comets have a neighbour within [\d.]+ px \(the tracks' longest step\); mtrack withholds the rate above 29%\.\n/u);
    // The page holds the imported tracks. `mt_compare` provides the comparison.
    assert.match(summary, /\nThe page shows these tracks only; mt_compare on \/\S+ and \/\S+ sets them beside mtrack's\.\n$/u, summary);
    // Tool names and file paths are handles the assistant acts on; nothing else reads as code.
    const prose = text.replace(/(^|\s)\/\S+/gu, '$1').replace(/\bmt_[a-z_]+\b/gu, '');
    assert.doesNotMatch(prose, /\b(?:json|schema|sha|mtrack\.[a-z_]+|[a-z]+_[a-z]+)\b/u, 'the reply names code');
    const report = imported.structuredContent;
    for (const key of ['result_path', 'viewer_bundle_path', 'html_path', 'mtrack_result_path']) {
      assert(existsSync(report[key]), `${key} was not written`);
      assert(text.includes(report[key]) || key === 'mtrack_result_path', `${key} is not in the reply text`);
    }
    // True tracks on a sparse movie: nearly every point sits on a comet mtrack finds too.
    assert(report.movie_comets.n_points_on_no_comet <= 0.1 * report.movie_comets.n_points_checked, JSON.stringify(report.movie_comets));
    assert(report.comparison.n_imported_tracks_matched >= 0.8 * report.comparison.n_imported_tracks, JSON.stringify(report.comparison));

    // mtrack's own result, passed back in: the same comparison without a second run.
    const again = await call({ movie_path: movie, tracks_path: join(directory, 'tracks.csv'), tracker_name: 'TrackMate', mtrack_result_path: report.mtrack_result_path });
    assert.notEqual(again.isError, true, JSON.stringify(again.content).slice(0, 800));
    assert.equal(again.structuredContent.comparison.n_imported_tracks_matched, report.comparison.n_imported_tracks_matched);

    const swapped = await call({ movie_path: movie, tracks_path: join(directory, 'swapped.csv'), tracker_name: 'TrackMate' });
    assert.equal(swapped.isError, true);
    assert.match(swapped.content[0].text, /x and y look swapped/u);
    assert.doesNotMatch(swapped.content[0].text, /Traceback|File "/u);

    const exportCall = args => client.callTool({ name: 'mt_export', arguments: args }, undefined, { timeout: 300_000 });
    const napari = await exportCall({ result_path: report.result_path, to: 'napari' });
    assert.notEqual(napari.isError, true, JSON.stringify(napari.content).slice(0, 800));
    const napariText = napari.content[0].text;
    writeFileSync(join(directory, 'export-reply.txt'), napariText);
    // A line that runs as pasted: it makes the viewer and adds the tracks. The export finds the movie beside the
    // result or in the working folder and loads it; when it cannot, the movie is named.
    assert.match(napariText, /^Wrote [\d,]+ tracks \([\d,]+ observed points\) as napari\.\nIn Python with napari installed, paste: import napari, numpy(?:, tifffile)?; viewer = napari\.Viewer\(\); (?:viewer\.add_image\(tifffile\.imread\("\/\S+\/movie\.tif"\), name="movie"\); )?viewer\.add_tracks\(numpy\.loadtxt\("\/\S+\.csv", delimiter=",", skiprows=1\), name="tracks"\); napari\.run\(\)(?:\nOpen movie\.tif in the same viewer; the tracks are in its pixels\.)?\n\nFiles\n\/\S+\.csv$/u, napariText);
    assert.notEqual(/add_image/u.test(napariText), /\nOpen movie\.tif/u.test(napariText), 'the movie is neither loaded nor named, or both');
    const pasted = napariText.split('\n')[1].replace(/^In Python with napari installed, paste: /u, '');
    const parsed = spawnSync(python, ['-c', 'import ast, sys; ast.parse(sys.argv[1])', pasted], { encoding: 'utf8' });
    assert.equal(parsed.status, 0, `the napari line is not valid Python: ${parsed.stderr}`);
    assert.equal(readFileSync(napari.structuredContent.path, 'utf8').split('\n')[0], 'track_id,t,y,x');
    assert(readWords(napariText) <= 60);
    // Tracks use the pixels of the selected plane. The reply explains why it omits the raw
    // stack from the overlay command.
    const stackedPath = join(directory, 'stacked.result.json');
    const restacked = spawnSync(python, ['-c', [
      'import sys, dataclasses',
      'from mtrack import io',
      'result = io.read_result(sys.argv[1])',
      'result.source = dataclasses.replace(result.source, effective_axes="TZYX")',
      'io.write_result(result, sys.argv[2], include_detections=False)',
    ].join('\n'), report.result_path, stackedPath], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: join(repositoryRoot, 'python/src') } });
    assert.equal(restacked.status, 0, restacked.stderr);
    const stackedReply = await exportCall({ result_path: stackedPath, to: 'napari' });
    assert.notEqual(stackedReply.isError, true, JSON.stringify(stackedReply.content).slice(0, 800));
    const stackedText = stackedReply.content[0].text;
    writeFileSync(join(directory, 'export-stacked-reply.txt'), stackedText);
    // The result sits beside movie.tif, so the export finds the movie and could have loaded it.
    assert.equal(stackedReply.structuredContent.movie_path, movie);
    assert.doesNotMatch(stackedText, /add_image/u, stackedText);
    assert.match(stackedText, /\nMovie left out: its raw TZYX stack would put the tracks on the wrong pixels\.\n/u, stackedText);
    assert(wordsAboveFiles(stackedText) <= ABOVE_FILES_LIMIT, stackedText);

    // csv_prefix in a folder that does not exist yet: the folder is made, as mt_synth makes output_dir.
    const prefix = join(directory, 'new-folder', 'deeper', 'cell');
    const tables = await client.callTool({ name: 'mt_track', arguments: { movie_path: movie, csv_prefix: prefix, output_path: join(directory, 'with-tables.json') } }, undefined, { timeout: 600_000 });
    assert.notEqual(tables.isError, true, JSON.stringify(tables.content).slice(0, 800));
    assert(existsSync(`${prefix}_tracks.csv`) && existsSync(`${prefix}_points.csv`), 'csv_prefix in a new folder wrote no tables');

    const ctc = await exportCall({ result_path: report.result_path, to: 'ctc', output_path: join(directory, 'ctc') });
    assert.notEqual(ctc.isError, true, JSON.stringify(ctc.content).slice(0, 800));
    assert(existsSync(join(directory, 'ctc', 'res_track.txt')));
    const again2 = await exportCall({ result_path: report.result_path, to: 'ctc', output_path: join(directory, 'ctc') });
    assert.equal(again2.isError, true);
    assert.match(again2.content[0].text, /already exists/u);
  });
  pass('mt_import_tracks answers first with both rates, the matching rule and the comet check, refuses swapped axes; mt_export writes napari (a line that runs as pasted) and CTC files and never replaces one; csv_prefix makes its folder');
}
