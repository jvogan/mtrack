export const VIEWER_BUILD_ENVIRONMENT_KEYS = Object.freeze([
  'MTRACK_VIEWER_BUNDLE',
  'MTRACK_VIEWER_CSS',
  'MTRACK_ALLOW_DIAGNOSTIC_PLACEHOLDER',
]);

/** External viewer inputs are one reviewed unit; mixing one with local dist is refused. */
export function viewerOverridePair(environment = process.env) {
  const bundle = environment.MTRACK_VIEWER_BUNDLE?.trim() || null;
  const css = environment.MTRACK_VIEWER_CSS?.trim() || null;
  if ((bundle === null) !== (css === null)) {
    throw new Error(
      'MTRACK_VIEWER_BUNDLE and MTRACK_VIEWER_CSS must be set together; refusing to mix an external asset with viewer/dist.',
    );
  }
  return bundle === null ? null : { bundle, css };
}

/** A production build is a function of repository inputs, never ambient diagnostic state. */
export function productionViewerBuildEnvironment(environment = process.env) {
  const clean = { ...environment };
  for (const name of VIEWER_BUILD_ENVIRONMENT_KEYS) delete clean[name];
  return clean;
}
