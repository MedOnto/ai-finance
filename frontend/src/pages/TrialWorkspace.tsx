import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import TrialExpenses from './TrialExpenses';
import AlertClosureCard from '../components/alert/AlertClosureCard';
import InlineAlert from '../components/ui/InlineAlert';
import EmptyState from '../components/ui/EmptyState';
import { budgetApi, trialApi, type TrialAlert } from '../services/api';
import { useAppStore } from '../store';

const money = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
const stageLabels: Record<TrialAlert['stage'], string> = {
  respond: '待业务整改',
  confirm: '待财务 BP 确认',
  scheduled: '待到期复核',
  review: '已到期，待复核',
  closed: '已办结',
  reviewed: '已复核',
};
const taskActions: Partial<Record<TrialAlert['stage'], string>> = {
  respond: '提交整改',
  confirm: '确认整改',
  review: '记录复核',
};
const roleLabels: Record<string, string> = {
  dept_head: '业务负责人',
  finance_bp: '财务 BP',
  center_manager: '中心负责人',
  employee: '试用协调人',
};

export default function TrialWorkspace({ features = [] }: { features?: string[] }) {
  const user = useAppStore(state => state.user);
  const logout = useAppStore(state => state.logout);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [searchParams] = useSearchParams();
  const alertId = searchParams.get('alert_id');
  const isExpense = searchParams.get('view') === 'expenses';
  const isBudget = pathname === '/budget';
  const [budgetPage, setBudgetPage] = useState(1);
  const alerts = useQuery({
    queryKey: ['trial-alerts', user?.user_id],
    queryFn: async () => {
      const response = await trialApi.alerts();
      if (!response.success || !response.data) throw new Error(response.message || '预警加载失败');
      return response.data;
    },
    enabled: !isExpense && !isBudget && !alertId,
    refetchInterval: 60000,
  });
  const budgets = useQuery({
    queryKey: ['trial-budgets', user?.user_id, budgetPage],
    queryFn: async () => {
      const response = await budgetApi.getItems({ page: budgetPage, page_size: 20 });
      if (!response.success || !response.data) throw new Error(response.message || '预算加载失败');
      return response;
    },
    enabled: isBudget,
  });
  const items = alerts.data ?? [];
  const groups = [
    { title: '待我处理', empty: '当前没有分配给你的待办。', rows: items.filter(item => item.mine) },
    { title: '等待跟进', empty: '没有等待他人处理或尚未到期的事项。', rows: items.filter(item => !item.mine && !['closed', 'reviewed'].includes(item.stage)) },
    { title: '历史记录', empty: '暂无办结记录。', rows: items.filter(item => ['closed', 'reviewed'].includes(item.stage)) },
  ];

  return (
    <div className="min-h-screen bg-surface-50 text-surface-800">
      <header className="border-b border-surface-200 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-5 py-4">
          <Link to="/dashboard" className="font-semibold text-finance-800">集团财务试用工作台</Link>
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <span>{user?.display_name} · {roleLabels[user?.role || ''] || user?.role} · {user?.center_id}</span>
            <button type="button" className="btn-secondary" onClick={() => { logout(); navigate('/login', { replace: true }); }}>退出登录</button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl space-y-5 px-5 py-6">
        <nav aria-label="试用功能" className="flex gap-2">
          <Link className={isBudget || isExpense ? 'btn-secondary' : 'btn-primary'} to="/dashboard">本周拍板</Link>
          <Link className={isBudget ? 'btn-primary' : 'btn-secondary'} to="/budget">预算查询</Link>
          <Link className={isExpense ? 'btn-primary' : 'btn-secondary'} to="/dashboard?view=expenses">报销试用</Link>
          {features.includes('ai_read') && <Link className="btn-secondary" to="/ai-agent">只读 AI 助手</Link>}
          {features.includes('analysis_read') && ['finance_bp', 'center_manager', 'dept_head'].includes(user?.role || '') && <Link className="btn-secondary" to="/analysis">本中心经营分析</Link>}
        </nav>
        {isExpense ? <TrialExpenses canSubmit={user?.role === 'employee' || user?.role === 'dept_head'} userId={user?.user_id || ''} selectedBudget={searchParams.get('budget_id') || undefined} /> : isBudget ? (
          <section className="surface-card space-y-4">
            <h1 className="text-xl font-bold text-finance-800 font-display">本中心预算</h1>
            {budgets.isPending ? <p role="status">正在加载预算…</p> : budgets.isError ? (
              <p role="alert">预算加载失败。 <button className="btn-secondary" onClick={() => budgets.refetch()}>重试</button></p>
            ) : (
              <>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-surface-200">
                        <th className="table-th">预算项目</th>
                        <th className="table-th">年度预算</th>
                        <th className="table-th">累计核销</th>
                        <th className="table-th">状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(budgets.data.data ?? []).map(budget => (
                        <tr key={budget.budget_id} className="border-b border-surface-100">
                          <td className="p-2">{budget.budget_name || budget.budget_id}<br /><Link to={`/dashboard?view=expenses&budget_id=${encodeURIComponent(budget.budget_id)}`}>{budget.budget_id}</Link></td>
                          <td className="p-2">{budget.annual_amount == null ? '—' : money.format(Number(budget.annual_amount))}</td>
                          <td className="p-2">{budget.used_amount == null ? '—' : money.format(Number(budget.used_amount))}</td>
                          <td className="p-2">{budget.status || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {budgets.data.total === 0 && <p className="text-sm text-surface-600">暂无本中心预算。</p>}
                {budgets.data.total > 20 && (
                  <div className="flex items-center gap-3">
                    <button className="btn-secondary" disabled={budgetPage === 1} onClick={() => setBudgetPage(budgetPage - 1)}>上一页</button>
                    <span>第 {budgetPage} 页</span>
                    <button className="btn-secondary" disabled={budgetPage * 20 >= budgets.data.total} onClick={() => setBudgetPage(budgetPage + 1)}>下一页</button>
                  </div>
                )}
              </>
            )}
          </section>
        ) : alertId ? (
          <section className="max-w-3xl space-y-3">
            <Link className="text-sm text-finance-700 underline" to="/dashboard">返回本周拍板</Link>
            <h1 className="text-xl font-bold text-finance-800 font-display">预算超支预警</h1>
            <p className="text-sm text-surface-600">{alertId}</p>
            <AlertClosureCard key={alertId} alertId={alertId} trial onUpdate={() => alerts.refetch()} />
          </section>
        ) : (
          <section className="space-y-4">
            <div className="flex items-center justify-between">
              <div>
                <h1 className="text-xl font-bold text-finance-800 font-display">本周拍板</h1>
                <p className="mt-1 text-sm text-surface-600">本中心预算超支待办，按截止时间排序。</p>
              </div>
              <button className="btn-secondary" disabled={alerts.isFetching} onClick={() => alerts.refetch()}>刷新</button>
            </div>
            {alerts.isPending ? <p role="status">正在加载预算待办…</p> : alerts.isError ? (
              <InlineAlert>预算待办加载失败，请刷新重试。</InlineAlert>
            ) : groups.map(group => (
              <section key={group.title} className="overflow-hidden rounded-xl border border-surface-200 bg-white">
                <h2 className="px-4 py-3 font-semibold text-finance-800">{group.title} <span className="ml-1 text-sm text-surface-500">{group.rows.length}</span></h2>
                {group.rows.length === 0 ? <EmptyState compact description={group.empty} /> : (
                  <div className="overflow-x-auto">
                    <table className="w-full min-w-[650px] text-left text-sm">
                      <thead className="border-y border-surface-200 bg-surface-50">
                        <tr>
                          <th scope="col" className="px-4 py-2 font-medium">预算项目</th>
                          <th scope="col" className="px-4 py-2 text-right font-medium">触发时超支</th>
                          <th scope="col" className="px-4 py-2 font-medium">责任角色</th>
                          <th scope="col" className="px-4 py-2 font-medium">截止时间</th>
                          <th scope="col" className="px-4 py-2 font-medium">状态</th>
                          <th scope="col" className="px-4 py-2 text-right font-medium">操作</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-surface-100">
                        {group.rows.map(item => (
                          <tr key={item.alert_id}>
                            <th scope="row" className="px-4 py-3 font-medium text-finance-800">
                              {item.budget_name || item.budget_id}
                              {item.budget_name && <span className="block text-xs font-normal text-surface-500">{item.budget_id}</span>}
                            </th>
                            <td className="whitespace-nowrap px-4 py-3 text-right font-medium tabular-nums text-alert-700">
                              {money.format(Number(item.trigger_value) - Number(item.threshold_value))}
                            </td>
                            <td className="whitespace-nowrap px-4 py-3">
                              {item.stage === 'respond' ? '业务负责人' : '财务 BP'}
                            </td>
                            <td className="whitespace-nowrap px-4 py-3 tabular-nums">
                              {item.deadline ? item.deadline.replace('T', ' ').slice(0, 16) : '未设截止'}
                              {item.overdue && <span className="ml-2 text-xs font-medium text-alert-700">已逾期</span>}
                            </td>
                            <td className="whitespace-nowrap px-4 py-3">{stageLabels[item.stage]}</td>
                            <td className="whitespace-nowrap px-4 py-3 text-right">
                              <Link className={item.mine ? 'btn-primary' : 'btn-secondary'} to={`/alert?alert_id=${encodeURIComponent(item.alert_id)}`}>
                                {item.mine ? taskActions[item.stage] : '查看详情'}
                              </Link>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            ))}
          </section>
        )}
      </main>
    </div>
  );
}
