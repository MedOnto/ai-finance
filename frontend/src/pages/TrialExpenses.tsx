import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { trialExpenseApi } from '../services/api';

const empty = { budget_id: '', amount: '', description: '', invoice_number: '' };

export default function TrialExpenses({ canSubmit, userId, selectedBudget }: {
  canSubmit: boolean; userId: string; selectedBudget?: string;
}) {
  const [form, setForm] = useState({ ...empty, budget_id: selectedBudget || '' });
  const requestId = useRef(crypto.randomUUID());
  const [id, setId] = useState('');
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const list = useQuery({ queryKey: ['trial-expense', userId], queryFn: trialExpenseApi.list, retry: false });
  const detail = useQuery({
    queryKey: ['trial-expense-detail', userId, id], queryFn: () => trialExpenseApi.detail(id), enabled: !!id,
  });
  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError('');
    try {
      await action();
      await list.refetch();
      if (id) await detail.refetch();
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败');
    } finally {
      setBusy(false);
    }
  }
  const record = detail.data;
  return (
    <section className="space-y-4">
      <div>
        <h1 className="text-xl font-bold text-finance-800 font-display">报销申请与审批</h1>
        <p className="page-desc">提交报销并跟进审批状态</p>
      </div>
      {list.isPending && <p role="status" className="text-sm text-surface-500">正在加载报销…</p>}
      {list.isError && (
        <p role="alert" className="text-alert-700 text-sm">
          {list.error.message}{' '}
          <button className="btn-secondary" onClick={() => list.refetch()}>重试</button>
        </p>
      )}
      {list.isSuccess && canSubmit && (
        <form className="surface-card grid gap-3 sm:grid-cols-2" onSubmit={e => {
          e.preventDefault();
          void run(async () => {
            const row = await trialExpenseApi.submit({ ...form, request_id: requestId.current });
            setId(row.expense_id);
            requestId.current = crypto.randomUUID();
            setForm(empty);
          });
        }}>
          {([
            ['budget_id', '预算编号'], ['amount', '金额（元）'], ['invoice_number', '发票号'], ['description', '报销用途'],
          ] as const).map(([field, label]) => (
            <label key={field} className="block text-sm text-surface-700">
              {label}
              <input
                required
                value={form[field]}
                maxLength={field === 'description' ? 500 : undefined}
                inputMode={field === 'amount' ? 'decimal' : undefined}
                className="input-field mt-1 w-full"
                onChange={e => setForm({ ...form, [field]: e.target.value })}
              />
            </label>
          ))}
          <button disabled={busy} className="btn-primary self-end">提交报销</button>
        </form>
      )}
      {error && <p role="alert" className="text-alert-700 text-sm">{error}</p>}
      {list.isSuccess && <div className="surface-card space-y-2">
        <h2 className="section-title">我的申请和审批</h2>
        {!list.data.length && <p className="text-sm text-surface-500">暂无报销事项</p>}
        {list.data.map(row => (
          <button
            className="block w-full text-left text-sm text-finance-700 hover:bg-finance-50 rounded-lg px-2 py-1.5 transition-colors"
            key={row.expense_id}
            onClick={() => { setId(row.expense_id); setComment(''); setError(''); }}
          >
            {row.expense_id} · {row.description} · ¥{row.amount} · {row.status}
          </button>
        ))}
      </div>}
      {id && detail.isPending && <p role="status" className="text-sm text-surface-500">正在加载追溯记录…</p>}
      {detail.isError && <p role="alert" className="text-alert-700 text-sm">{detail.error.message}</p>}
      {record && <div className="surface-card space-y-3 text-sm">
        <h2 className="section-title">{record.expense_id} · {record.status}</h2>
        <p className="text-surface-600">预算 {record.budget_id} · ¥{record.amount} · 申请人 {record.applicant_id}</p>
        <p className="text-surface-600">预算占用 {record.occupation || '暂无记录'}</p>
        <h3 className="text-sm font-semibold text-finance-800">审批记录</h3>
        {record.steps.map(step => (
          <p key={step.id} className="text-surface-600">
            {step.role} · {step.actor} · {step.action} {step.at?.replace('T', ' ').slice(0, 16)} {step.comment}
          </p>
        ))}
        {record.approval_id && (
          <div className="flex flex-wrap items-end gap-2">
            <label className="text-sm text-surface-700">
              审批意见
              <input className="input-field mt-1 block" value={comment} onChange={e => setComment(e.target.value)} />
            </label>
            {['通过', '驳回'].map(action => (
              <button
                key={action}
                className="btn-secondary"
                disabled={busy || !comment.trim()}
                onClick={() => void run(() => trialExpenseApi.decide(record.expense_id, record.approval_id!, action, comment))}
              >
                {action}
              </button>
            ))}
          </div>
        )}
        {record.can_cancel && (
          <button className="btn-secondary" disabled={busy} onClick={() => void run(() => trialExpenseApi.cancel(record.expense_id))}>
            撤回申请
          </button>
        )}
        {record.writeoff && (
          <p className="text-surface-600">
            核销单 {record.writeoff.id} · ¥{record.writeoff.amount} · {record.writeoff.at.replace('T', ' ').slice(0, 16)}
            {record.writeoff.voucher_ref ? ` · 凭证 ${record.writeoff.voucher_ref}` : ' · 凭证尚未接通'}
          </p>
        )}
        {record.reconciliation && (
          <div className="space-y-1 text-surface-600">
            <h3 className="text-sm font-semibold text-finance-800">同一笔报销对账</h3>
            <p>申请 ¥{record.reconciliation.application.amount} · 发票 {record.reconciliation.application.invoice || '无'}</p>
            <p>占用 {record.reconciliation.occupation ? `¥${record.reconciliation.occupation.amount} · ${record.reconciliation.occupation.status}` : '无'}</p>
            <p>核销 {record.reconciliation.writeoff ? `¥${record.reconciliation.writeoff.amount}` : '无'}</p>
            <p>凭证 {record.reconciliation.voucher ? `${record.reconciliation.voucher.kind} ${record.reconciliation.voucher.reference} · ¥${record.reconciliation.voucher.amount}` : '未接通'}</p>
            <p>{record.reconciliation.balanced ? '申请、占用、核销与凭证金额一致' : '尚未完成金额勾稽'}</p>
            {Object.entries(record.reconciliation.handlers).map(([key, handler]) => (
              <p key={key}>{handler.who}：{handler.action}</p>
            ))}
          </div>
        )}
        <h3 className="text-sm font-semibold text-finance-800">业务留痕</h3>
        {record.decisions.map(event => <p key={event.id} className="text-surface-600">{event.id} · {event.reason}</p>)}
      </div>}
    </section>
  );
}
