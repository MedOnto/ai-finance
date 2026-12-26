import { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { Bot, X } from 'lucide-react';
import ChatPage from '../../pages/ChatPage';
import { useAppStore } from '../../store';

interface Selection {
  key: string;
  id: string;
}

export function useCopilotSelection(key: string, id?: string | null) {
  useEffect(() => {
    if (id) useAppStore.getState().setCopilotSelection({ key, id });
    return () => useAppStore.getState().setCopilotSelection(null);
  }, [key, id]);
}

const businessPages = new Set(['/budget', '/alert', '/expense', '/analysis', '/pipeline']);

export default function CopilotDrawer() {
  const { pathname, search } = useLocation();
  const user = useAppStore(state => state.user);
  const selection: Selection | null = useAppStore(state => state.copilotSelection);
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [pathname]);
  if (!businessPages.has(pathname)) return null;

  const fields: Record<string, string> = { page: pathname.slice(1) };
  const params = new URLSearchParams(search);
  for (const key of ['alert_id', 'budget_id', 'expense_id', 'period', 'pipeline_id']) {
    const value = params.get(key);
    if (value) fields[key] = value;
  }
  if (selection) fields[selection.key] = selection.id;
  if (user?.center_id) fields.center_id = user.center_id;

  return open ? (
    <aside aria-label="业务助手" className="fixed right-0 top-0 z-40 flex h-screen w-full max-w-xl flex-col border-l border-surface-200 bg-white shadow-xl">
      <header className="flex items-center justify-between border-b border-surface-200 p-4">
        <div><h2 className="font-semibold">业务助手</h2>
          {selection && <p className="mt-1 text-xs text-surface-600">{selection.id}</p>}
        </div>
        <button type="button" className="btn-ghost" aria-label="关闭业务助手" onClick={() => setOpen(false)}><X size={18} /></button>
      </header>
      <div className="min-h-0 flex-1 p-3"><ChatPage businessContext={fields} compact /></div>
    </aside>
  ) : (
    <button className="btn-secondary fixed bottom-14 right-6 z-30" type="button" onClick={() => setOpen(true)}>
      <Bot size={16} />业务助手
    </button>
  );
}
