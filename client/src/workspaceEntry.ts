import type { Assistant, User } from './types';

type Entry = { member: string; assistant: string; historyNames: Record<string, string> };
const raw = (import.meta as ImportMeta & { env?: Record<string, string> }).env?.VITE_WORKSPACE_ENTRY;
const configured: Entry | undefined = raw ? JSON.parse(raw) : undefined;

async function fingerprint(id: string) {
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(id));
  return Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2, '0')).join('');
}

// Only the picker is curated. History and server permissions keep the original IDs.
export async function workspaceEntry(user: User, assistants: Assistant[], entry = configured) {
  if (!entry || user.role !== 'member' || !globalThis.crypto?.subtle || await fingerprint(user.id) !== entry.member) {
    return { assistants, pinnedId: undefined };
  }
  let pinnedId = '';
  const history = await Promise.all(assistants.map(async assistant => {
    const key = await fingerprint(assistant.id);
    if (key === entry.assistant && assistant.scope === 'private' && assistant.owner_id === user.id && assistant.enabled) {
      pinnedId = assistant.id;
    }
    const name = entry.historyNames[key];
    return name ? { ...assistant, name } : assistant;
  }));
  return { assistants: history, pinnedId };
}
