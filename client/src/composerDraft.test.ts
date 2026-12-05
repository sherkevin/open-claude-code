import { afterEach, expect, it, vi } from 'vitest';
import { composerScope } from './browserDraftStorage';
import type { Submission } from './composerDraft';

vi.mock('react', () => ({
  useState: (init: () => unknown) => [init()],
  useLayoutEffect: (commit: () => void) => commit(),
  useSyncExternalStore: (_subscribe: unknown, read: () => unknown) => read(),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

const request: Submission = { id: 'retry-id', signature: 'original', queued: false };

it.each([undefined, request])('restores a transferred draft on reload before any edit, including %j', async submission => {
  const saved = new Map<string, string>();
  vi.stubGlobal('sessionStorage', {
    getItem: (key: string) => saved.get(key),
    setItem: (key: string, value: string) => saved.set(key, value),
    removeItem: (key: string) => saved.delete(key),
  });
  const first = await import('./composerDraft');
  const draft = first.useComposerDraft('owner', 'new-chat', '  带入的草稿  ', submission);
  expect(saved.size).toBe(1);
  vi.resetModules();
  const refreshed = await import('./composerDraft');
  const restored = refreshed.useComposerDraft('owner', 'new-chat', '');
  expect(restored.draft).toEqual(draft.draft);
  expect(restored.draft.submission).toEqual(submission);
  expect(refreshed.useComposerDraft('other', 'new-chat', '').draft.text).toBe('');
  expect(refreshed.useComposerDraft('owner', 'other-chat', '').draft.text).toBe('');
  if (submission) restored.finishSubmission(submission.id, restored.readDraft());
  else restored.setText('');
  expect(saved.size).toBe(0);
});

it('keeps the stored draft and its request ID when navigation supplies stale text', async () => {
  const existing = { text: '已修改', files: [], skills: [], submission: request };
  const saved = { [composerScope('owner', 'chat')]: JSON.stringify(existing) };
  vi.stubGlobal('sessionStorage', {
    getItem: (key: string) => saved[key],
    setItem: (key: string, value: string) => { saved[key] = value; },
  });
  const { useComposerDraft } = await import('./composerDraft');
  expect(useComposerDraft('owner', 'chat', '旧草稿').draft).toEqual(existing);
  expect(JSON.parse(saved[composerScope('owner', 'chat')])).toEqual(existing);
});
