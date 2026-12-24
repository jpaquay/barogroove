import { describe, expect, it, vi } from 'vitest';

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
});
