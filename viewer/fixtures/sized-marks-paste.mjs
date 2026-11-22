// Generate text at the size limits without long repeated strings in the fixtures.
export function sizedMarksPaste(field, n) {
  const head = id => 'mtrack mark ' + id + ' · cell.tif\n';
  const point = 'frame 3 (Fiji 4) · point x 1.0, y 2.0 px';
  if (field === 'marks') return Array.from({ length: n }, (_, i) => head('m' + (i + 1)) + point).join('\n\n');
  if (field === 'points') {
    const vertices = Array.from({ length: n }, (_, i) => 'x ' + (i % 100) + '.0, y ' + Math.floor(i / 100) + '.0');
    return head('m1') + 'frame 3 (Fiji 4) · polygon ' + vertices.join('; ') + ' px';
  }
  if (field === 'track_ids') return head('m1') + point + ' · tracks ' + Array.from({ length: n }, (_, i) => i).join(', ');
  if (field === 'note') return head('m1') + point + '\nnote: ' + 'n'.repeat(n);
  if (field === 'id') return head('m'.repeat(n)) + point;
  throw new Error('Unknown size fixture field ' + field);
}
