import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { inboxApi } from '../services/api';
import { useAppStore } from '../store';
import EmptyState from '../components/ui/EmptyState';
import PageHeader from '../components/ui/PageHeader';

export function useInbox() {
  const userId = useAppStore(state => state.user?.user_id);
  return useQuery({
    queryKey: ['inbox', userId],
    queryFn: async () => {
      const result = await inboxApi.list();
      if (!result.success || !result.data) throw new Error(result.message || '待办读取失败');
      return result.data;
    },
    enabled: !!userId,
    refetchInterval: 60_000,
  });
}

const labels = { approval: '报销审批', expense: '费用报销', alert: '预警处理',
                 pending: '其他待办', workflow: '财务会签', report: '报告签认' };

export default function InboxPage() {
  const inbox = useInbox();
  return (
    <section className="space-y-4">
      <PageHeader title="我的待办" actions={<button className="btn-secondary" onClick={() => inbox.refetch()}>刷新</button>} />
      {inbox.isPending ? <p role="status">正在加载待办…</p> : inbox.isError ? (
        <p role="alert" className="text-alert-700">{inbox.error.message}</p>
      ) : inbox.data.items.length === 0 ? <EmptyState description="当前没有待处理事项。" /> : (
        <div className="surface-card overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead><tr><th className="table-th">事项</th><th className="table-th">来源</th><th className="table-th">截止</th><th className="table-th">操作</th></tr></thead>
            <tbody>
              {inbox.data.items.map(task => (
                <tr key={`${task.kind}-${task.id}`} className="border-t border-surface-200">
                  <td className="p-3">{task.title}</td>
                  <td className="p-3">{labels[task.kind]}</td>
                  <td className="p-3 tabular-nums">{task.deadline?.replace('T', ' ').slice(0, 16) || '—'}</td>
                  <td className="p-3">{task.path && <Link className="btn-secondary" to={task.path}>打开</Link>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
