/// <reference types="node" />
import { describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const mountMock = vi.fn();

vi.mock('svelte', () => ({
  mount: mountMock,
}));

vi.mock('../App.svelte', () => ({
  default: {},
}));

describe('main boot mount', () => {
  it('clears the inline boot skeleton from #app before calling Svelte 5 mount()', async () => {
    document.body.innerHTML =
      '<div id="app"><main class="bg-boot-shell"><h1>BAROGROOVE</h1></main></div>';
    const target = document.getElementById('app')!;
    let childrenAtMount = -1;
    let skeletonAtMount: Element | null = null;

    mountMock.mockImplementationOnce((_component, opts: { target: HTMLElement }) => {
      childrenAtMount = opts.target.childNodes.length;
      skeletonAtMount = opts.target.querySelector('.bg-boot-shell');
      return {};
    });

    vi.resetModules();
    await import('../main');

    expect(mountMock).toHaveBeenCalledTimes(1);
    expect(childrenAtMount).toBe(0);
    expect(skeletonAtMount).toBeNull();
    expect(target.querySelector('.bg-boot-shell')).toBeNull();
  });

  it('ships an accessible light/dark pre-hydration instrument card with reduced-motion safeguard and sw cache bump', () => {
    const webRoot = path.resolve(__dirname, '../..');
    const indexHtml = fs.readFileSync(path.join(webRoot, 'index.html'), 'utf-8');
    const bootCss = fs.readFileSync(path.join(webRoot, 'src', 'styles', 'boot.css'), 'utf-8');
    const swJs = fs.readFileSync(path.join(webRoot, 'public', 'sw.js'), 'utf-8');

    expect(indexHtml).toContain('bg-boot-topbar');
    expect(indexHtml).toContain('bg-boot-dial-svg');
    expect(indexHtml).toContain('Brussels');
    expect(indexHtml).toContain('href="/src/styles/boot.css"');
    expect(indexHtml).not.toMatch(/<style\b/i);
    expect(indexHtml).toContain('rel="preload"');
    expect(bootCss).toContain('prefers-color-scheme: light');
    expect(bootCss).toContain('prefers-reduced-motion: reduce');
    expect(swJs).toContain("CACHE_PREFIX + 'v18'");
  });
});
