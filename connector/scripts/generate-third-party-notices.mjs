#!/usr/bin/env node

import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const connectorRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const lockPath = join(connectorRoot, 'package-lock.json');
const outputPath = join(connectorRoot, 'dist', 'THIRD_PARTY_NOTICES.txt');
// npm packages do not use one filename convention.  macOS's usual
// case-insensitive filesystem masked express-rate-limit's lowercase
// `license.md`, while the same locked package correctly failed closed on the
// Linux release runner.  Enumerate the common spellings explicitly so the
// notice inventory has identical inputs on both filesystems.
const licenseNames = [
  'LICENSE', 'LICENSE.md', 'LICENSE.txt', 'LICENCE', 'COPYING',
  'license', 'license.md', 'license.txt', 'licence', 'copying',
];

function productionPackages() {
  const lock = JSON.parse(readFileSync(lockPath, 'utf8'));
  return Object.entries(lock.packages ?? {})
    .filter(([packagePath, metadata]) => packagePath.startsWith('node_modules/') && metadata.dev !== true)
    .map(([packagePath]) => {
      const directory = join(connectorRoot, packagePath);
      const manifestPath = join(directory, 'package.json');
      if (!existsSync(manifestPath)) {
        throw new Error(`Installed production dependency has no package.json: ${packagePath}`);
      }
      const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
      const licensePath = licenseNames
        .map(name => join(directory, name))
        .find(candidate => existsSync(candidate));
      if (!licensePath) {
        throw new Error(`Production dependency ${manifest.name}@${manifest.version} has no recognised licence file.`);
      }
      const licenseText = readFileSync(licensePath, 'utf8').trim();
      if (!licenseText) throw new Error(`Licence file is empty for ${manifest.name}@${manifest.version}.`);
      return {
        id: `${manifest.name}@${manifest.version}`,
        declaredLicense: manifest.license ?? 'not declared',
        licenseText,
      };
    })
    .sort((left, right) => left.id < right.id ? -1 : left.id > right.id ? 1 : 0);
}

export function generateThirdPartyNotices(out = outputPath) {
  const packages = productionPackages();
  const groups = new Map();
  for (const package_ of packages) {
    const hash = createHash('sha256').update(package_.licenseText, 'utf8').digest('hex');
    const group = groups.get(hash) ?? { packages: [], text: package_.licenseText };
    group.packages.push(`${package_.id} (${package_.declaredLicense})`);
    groups.set(hash, group);
  }

  const sections = [
    'mtrack connector — third-party notices',
    '',
    'This generated file covers the production dependency closure used to build the bundled connector.',
    'The mtrack connector itself is licensed under MIT.',
  ];
  for (const group of groups.values()) {
    sections.push(
      '',
      '='.repeat(78),
      `Packages: ${group.packages.join(', ')}`,
      '-'.repeat(78),
      group.text,
    );
  }
  const contents = `${sections.join('\n')}\n`;
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, contents, 'utf8');
  return { out, packages: packages.length, licenseTexts: groups.size, bytes: Buffer.byteLength(contents, 'utf8') };
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  try {
    const result = generateThirdPartyNotices();
    process.stdout.write(
      `Wrote ${result.out} (${result.packages} production packages, ${result.licenseTexts} licence texts, ${result.bytes} bytes)\n`,
    );
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : error}\n`);
    process.exitCode = 1;
  }
}
