// @vitest-environment node
import { afterAll, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { Plugin } from 'vite';

// `brand` imports one value from Vite, which touches browser globals as it loads.
vi.mock('vite', () => ({ searchForWorkspaceRoot: (root: string) => root }));

import { BRAND_FILES, brand, readMark } from '../../../scripts/vite-plugins/brand';

const WEB = path.resolve(__dirname, '../../..');
const tempDirs: string[] = [];

function brandFolder(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'brand-assets-'));
  tempDirs.push(dir);
  const svg = '<svg viewBox="0 0 10 10"><path d="M0 0L10 10" stroke-linecap="round"/></svg>';
  for (const file of BRAND_FILES) {
    fs.writeFileSync(path.join(dir, file), file.endsWith('.svg') ? svg : 'png');
  }
  return dir;
}

function hook<T>(plugin: Plugin, name: keyof Plugin): T {
  const value = (plugin as unknown as Record<string, unknown>)[name] as T | undefined;
  if (!value) throw new Error(`no ${String(name)} hook`);
  return value;
}

afterAll(() => {
  for (const dir of tempDirs) fs.rmSync(dir, { recursive: true, force: true });
});

describe('brand assets on disk', () => {
  it('ships /logo.svg and /logo-dark.svg in public/ for a build without a brand folder', () => {
    for (const file of ['logo.svg', 'logo-dark.svg']) {
      const full = path.join(WEB, 'public', file);
      expect(fs.existsSync(full)).toBe(true);
      expect(fs.readFileSync(full, 'utf8')).toContain('<svg');
    }
  });
});

describe('the brand plugin', () => {
  it('aliases @brand-assets with forward slashes so Windows resolves the same as POSIX', () => {
    const plugin = brand(undefined, 'Aodink', WEB);
    const config = hook<() => { resolve: { alias: { find: RegExp; replacement: string }[] } }>(plugin, 'config');
    const replacement = config().resolve.alias[0].replacement;
    expect(replacement).not.toContain('\\');
    expect(replacement.endsWith('/src/assets/img/')).toBe(true);
    expect(fs.existsSync(`${replacement}logo.svg`)).toBe(true);
  });

  it('reads a logo outline through the ?mark loader at a native Windows path', () => {
    const plugin = brand(undefined, 'Aodink', WEB);
    const load = hook<(id: string) => { code: string } | null>(plugin, 'load');
    const watched: string[] = [];
    const id = `${path.join(WEB, 'src', 'assets', 'img')}${path.sep}logo.svg?mark`;
    const out = load.call({ addWatchFile: (f: string) => watched.push(f) }, id);
    expect(out?.code).toBe(`export default ${JSON.stringify(readMark(fs.readFileSync(path.join(WEB, 'src/assets/img/logo.svg'), 'utf8'), 'logo.svg'))};`);
    expect(watched).toEqual([path.join(WEB, 'src/assets/img/logo.svg')]);
  });

  it('serves /logo.svg from a brand folder in dev and emits it in the bundle', () => {
    const folder = brandFolder();
    const plugin = brand(folder, 'Aodink', WEB);
    const emitted: string[] = [];
    const generate = hook<(this: unknown) => void>(plugin, 'generateBundle');
    generate.call({ emitFile: (asset: { fileName: string }) => emitted.push(asset.fileName) });
    expect(emitted).toContain('logo.svg');
    expect(emitted).toContain('logo-dark.svg');

    let middleware: ((req: unknown, res: unknown, next: () => void) => void) | undefined;
    const configure = hook<(server: unknown) => void>(plugin, 'configureServer');
    configure({ middlewares: { use: (fn: typeof middleware) => { middleware = fn; } } });
    expect(middleware).toBeDefined();

    const headers: Record<string, string> = {};
    let body: unknown;
    let nextCalled = false;
    middleware!({ url: '/logo.svg?v=1' }, { setHeader: (k: string, v: string) => { headers[k] = v; }, end: (b: unknown) => { body = b; } }, () => { nextCalled = true; });
    expect(nextCalled).toBe(false);
    expect(headers['Content-Type']).toBe('image/svg+xml');
    expect(String(body)).toContain('<svg');
  });
});
