import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { analysisApi } from '../services/api';
import { useAppStore } from '../store';

export default function TrialAnalysisPage({ trial = true }: { trial?: boolean }) {
  const user = useAppStore(state => state.user);
  const [period, setPeriod] = useState(() => new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit',
  }).format(new Date()));
  const query = useQuery({
    queryKey: ['trial-analysis', user?.user_id, period],
    queryFn: async () => {
      const result = await analysisApi.getExecutionRates({ period });
      if (!result.success) throw new Error(result.message || '经营分析加载失败');
      return result.data || [];
    },
    enabled: Boolean(period),
  });

  return (
    <main className="mx-auto max-w-4xl space-y-4 p-6">
      {trial && <Link to="/dashboard" className="text-sm text-finance-700 underline">返回本周拍板</Link>}
      <h1 className="text-xl font-semibold">本中心预算执行</h1>
      <label className="block text-sm">
        统计期间 <input className="input-field ml-2" type="month" value={period} onChange={e => setPeriod(e.target.value)} />
      </label>
      {period && (query.isPending ? <p role="status">正在加载预算执行数据…</p> : query.isError ? (
        <p role="alert">{query.error.message}</p>
      ) : !query.data.length ? <p>该期间暂无预算执行数据。</p> : (
        <table className="surface-card w-full text-left text-sm">
          <thead><tr><th className="table-th">费用科目</th><th className="table-th">累计执行率</th><th className="table-th">年度执行率</th></tr></thead>
          <tbody>{query.data.map((row, i) => (
            <tr key={`${row.l1_code}-${i}`} className="border-t border-surface-200">
              <td className="p-3">{row.l1_code}</td>
              <td className="p-3 tabular-nums">{row.cumulative_rate == null ? '—' : `${row.cumulative_rate}%`}</td>
              <td className="p-3 tabular-nums">{row.annual_rate == null ? '—' : `${row.annual_rate}%`}</td>
            </tr>
          ))}</tbody>
        </table>
      ))}
    </main>
  );
}
