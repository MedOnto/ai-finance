import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { financialWorkflowApi, pendingItemApi } from '../services/api';
import type { FinancialAction, FinancialWorkflow, FinancialWorkflowKind } from '../services/api';
import { useAppStore } from '../store';
import PageHeader from '../components/ui/PageHeader';
import EmptyState from '../components/ui/EmptyState';
import InlineAlert from '../components/ui/InlineAlert';

const names: Record<FinancialWorkflowKind, string> = {
  zbb: '战略与零基预算会签',
  'next-cycle': '次年建议与待办',
  consolidation: '集团管理试算表',
  reserve: '紧急储备拨付',
  b2a: 'B→A 额度释放',
  correction: '已入账订正',
};
const actions: Record<string, string> = {
  create: '登记', submit: '提交审核', review: '财务会签', sign: '管委会签认',
  post: '确认入账', publish: '发布归档', return: '退回或撤回', complete: '完成待办',
};
const year = new Date().getFullYear();

function Field({ name, label, value, type = 'text', optional = false }: {
  name: string; label: string; value?: string; type?: string; optional?: boolean;
}) {
  return (
    <label className="block text-sm">
      {label}
      <input name={name} className="input-field mt-1 w-full" type={type} defaultValue={value} required={!optional} />
    </label>
  );
}

function parseLedger(input: string, entities: boolean) {
  const grouped = new Map<string, { entity?: string; source_ref: string; lines: { account: string; balance: string }[] }>();
  for (const line of input.split(/\r?\n/).map(value => value.trim()).filter(Boolean)) {
    const columns = line.split(',').map(value => value.trim());
    if (columns.length !== (entities ? 4 : 3) || columns.some(value => !value)) {
      throw new Error(entities ? '试算表每行需要法人、凭证引用、科目和余额' : '抵销每行需要凭证引用、科目和余额');
    }
    const [source_ref, account, balance] = entities ? columns.slice(1) : columns;
    const entity = entities ? columns[0] : undefined;
    const key = entity || source_ref;
    const group = grouped.get(key) || { entity, source_ref, lines: [] };
    if (group.source_ref !== source_ref) throw new Error('同一法人须使用同一份来源凭证');
    group.lines.push({ account, balance });
    grouped.set(key, group);
  }
  return [...grouped.values()];
}

export default function FinancialWorkflowPage() {
  const queryClient = useQueryClient();
  const [search] = useSearchParams();
  const tab = search.get('kind') as FinancialWorkflowKind | null;
  const kind = tab && Object.prototype.hasOwnProperty.call(names, tab) ? tab : 'zbb';
  const current = useAppStore(state => state.user);
  const [rows, setRows] = useState<FinancialWorkflow[]>([]);
  const [choices, setChoices] = useState<{ id: string | number; label: string }[]>([]);
  const [selected, select] = useState<FinancialWorkflow>();
  const [mine, setMine] = useState(false);
  const [note, setNote] = useState('');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [requestId, setRequestId] = useState(() => crypto.randomUUID());
  const [roster, setRoster] = useState<{ finance_reviewers: { user_id: string; name: string }[]; committee: { user_id: string; name: string }[]; finance_list_configured: boolean; committee_list_configured: boolean }>();
  const [tasks, setTasks] = useState<Array<{ id: string; title: string; due_date?: string | null; source_path?: string | null; reminder_sent?: boolean; status: string }>>([]);
  const isManager = ['admin', 'cfo', 'finance_bp', 'center_manager'].includes(current?.role || '');
  const canCreate = isManager && (kind !== 'consolidation' ||
    ['admin', 'cfo'].includes(current?.role || '') || (current?.role === 'finance_bp' && !current.center_id));

  const load = async () => {
    setError('');
    setLoading(true);
    try {
      setRows(await financialWorkflowApi.list(kind, mine));
    } catch (error) {
      setRows([]);
      setError(error instanceof Error ? error.message : '记录加载失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(); }, [kind, mine]);
  useEffect(() => {
    void financialWorkflowApi.roster().then(setRoster).catch(() => setRoster(undefined));
  }, []);
  useEffect(() => {
    if (kind !== 'next-cycle') return;
    void pendingItemApi.list().then(page => setTasks(page.data || [])).catch(() => setTasks([]));
  }, [kind, selected]);
  useEffect(() => {
    if (search.get('open')) return;
    select(undefined);
    setCreating(false);
    setNote('');
  }, [kind]);

  const open = async (id: string) => {
    setError('');
    try {
      select(await financialWorkflowApi.get(id));
      setNote('');
    } catch (error) {
      setError(error instanceof Error ? error.message : '详情加载失败');
    }
  };

  useEffect(() => {
    const id = search.get('open');
    if (id) void open(id);
  }, [search]);

  const showCreate = async () => {
    setError('');
    setChoices([]);
    select(undefined);
    try {
      if (kind === 'zbb' || kind === 'reserve' || kind === 'b2a') setChoices(await financialWorkflowApi.choices(kind));
      setRequestId(crypto.randomUUID());
      setCreating(true);
    } catch (error) {
      setError(error instanceof Error ? error.message : '可选来源加载失败');
    }
  };

  const create = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    const form = new FormData(event.currentTarget);
    const text = (key: string) => String(form.get(key) || '');
    const common = { request_id: requestId, evidence: text('evidence') };
    try {
      let data: Record<string, unknown>;
      if (kind === 'zbb') {
        data = {
          ...common, year: Number(text('year')), initiative_id: text('initiative_id'), constraint: text('constraint'),
          lines: [{ name: text('name'), l3_code: text('l3_code'), category: text('category'),
            level: text('level'), amount: text('amount'), justification: text('justification') }],
        };
      } else if (kind === 'reserve') {
        data = { ...common, budget_year: Number(text('year')), reserve_id: Number(text('reserve_id')),
          budget_id: text('budget_id'), amount: text('amount'), reason: text('reason') };
      } else if (kind === 'next-cycle') {
        data = { ...common, source_year: Number(text('source_year')), version_id: text('version_id'),
          center_id: text('center_id'), l1_code: text('l1_code'), l3_code: text('l3_code'),
          assignee_id: text('assignee_id'), due_date: text('due_date') };
      } else if (kind === 'b2a') {
        data = { ...common, budget_year: Number(text('year')), budget_id: text('budget_id'),
          release_amount: text('release_amount'), milestone_evidence: text('milestone_evidence') };
      } else if (kind === 'correction') {
        data = { ...common, original_id: text('original_id'), budget_year: Number(text('year')),
          budget_id: text('budget_id'), delta: text('delta'), reason: text('reason') };
      } else {
        const ledger = text('ledger');
        const rates = text('rates').split(/\r?\n/).map(value => value.trim()).filter(Boolean).map(line => {
          const [currency, rate] = line.split(',').map(value => value.trim());
          if (!currency || !rate) throw new Error('汇率每行需要币种和兑人民币汇率');
          return { currency, rate };
        });
        const accountMap = text('account_map').split(/\r?\n/).map(value => value.trim()).filter(Boolean).map(line => {
          const [source, target] = line.split(',').map(value => value.trim());
          if (!source || !target) throw new Error('科目映射每行需要原科目和试算科目');
          return { source, target };
        });
        data = {
          ...common, period: text('period'),
          entities: ledger ? [] : parseLedger(text('entities'), true),
          eliminations: parseLedger(text('eliminations'), false),
          ledger: ledger ? ledger.split(/\r?\n/).map(value => value.trim()).filter(Boolean).map(line => {
            const [entity, source_ref, account, currency, amount] = line.split(',').map(value => value.trim());
            if (!entity || !source_ref || !account || !currency || !amount) {
              throw new Error('账套每行需要法人、凭证引用、原科目、币种和金额');
            }
            return { entity, source_ref, account, currency, amount };
          }) : [],
          caliber: {
            purpose: '管理试算表',
            entities: text('scope').split(/[,，]/).map(value => value.trim()).filter(Boolean),
            account_map: accountMap,
            rates,
            elimination_basis: text('elimination_basis'),
            signer_duty: text('signer_duty'),
          },
        };
      }
      const row = await financialWorkflowApi.create(kind, data);
      setCreating(false);
      await load();
      await open(row.id);
    } catch (error) {
      setError(error instanceof Error ? error.message : '提交失败');
    } finally {
      setBusy(false);
    }
  };

  const decide = async (action: FinancialAction) => {
    if (!selected) return;
    setBusy(true);
    setError('');
    try {
      await financialWorkflowApi.decide(selected.id, action, note);
      void queryClient.invalidateQueries({ queryKey: ['inbox'] });
      await load();
      await open(selected.id);
    } catch (error) {
      setError(error instanceof Error ? error.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader title="财务会签与待办" description="战略会签、B→A 释放、账后订正、次年待办、管理试算表与紧急储备拨付" />
      {roster && (
        <p className="text-sm text-surface-600">
          财务会签：{roster.finance_list_configured ? roster.finance_reviewers.map(item => item.name || item.user_id).join('、') || '名单为空' : '未单独配置，沿用中心财务 BP 与集团财务角色'}
          。管委会签认：{roster.committee_list_configured ? roster.committee.map(item => item.name || item.user_id).join('、') : '尚未配置'}
        </p>
      )}
      <nav aria-label="流程类型" className="tab-bar flex-wrap">
        {(Object.keys(names) as FinancialWorkflowKind[]).map(key => (
          <Link
            key={key}
            to={`/financial-workflows?kind=${key}`}
            className={`tab-item ${kind === key ? 'tab-item-active' : ''}`}
          >
            {names[key]}
          </Link>
        ))}
      </nav>
      <div className="flex flex-wrap items-center gap-3">
        {canCreate && <button className="btn-primary" onClick={showCreate} disabled={busy}>新建{names[kind]}</button>}
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={mine} onChange={event => setMine(event.target.checked)} /> 分派给我
        </label>
        <button className="btn-secondary" onClick={load}>刷新</button>
      </div>
      {error && <InlineAlert>{error}</InlineAlert>}
      {creating && (
        <form onSubmit={create} className="glass-card space-y-4 p-5">
          <h2 className="font-semibold">新建{names[kind]}</h2>
          <div className="grid gap-4 md:grid-cols-2">
            {kind === 'zbb' && <>
              <label className="text-sm">战略举措
                <select name="initiative_id" required defaultValue={search.get('initiative') || ''} className="input-field mt-1 w-full">
                  <option value="">请选择规划中的战略举措</option>
                  {choices.map(item => <option key={item.id} value={item.id}>{item.label} · {item.id}</option>)}
                </select>
              </label>
              {!choices.length && <Link className="self-end text-finance-700 underline" to="/strategic">新建战略举措</Link>}
              <Field name="year" label="预算年度" type="number" value={String(year)} />
              <Field name="constraint" label="预算上限（元）" />
              <Field name="name" label="决策单元与预算项目名称" />
              <Field name="l3_code" label="明细科目编码" />
              <label className="text-sm">预算类别
                <select name="category" className="input-field mt-1 w-full"><option>A</option><option>B</option></select>
              </label>
              <label className="text-sm">决策包层级
                <select name="level" className="input-field mt-1 w-full"><option>最低</option><option>当前</option><option>增强</option></select>
              </label>
              <Field name="amount" label="申请预算（元）" />
              <Field name="justification" label="必要性说明" />
            </>}
            {kind === 'reserve' && <>
              <label className="text-sm">预算储备
                <select name="reserve_id" required className="input-field mt-1 w-full">
                  <option value="">选择储备</option>
                  {choices.map(item => <option key={item.id} value={item.id}>{item.label} · {item.id}</option>)}
                </select>
              </label>
              <Field name="budget_id" label="接收预算编号" />
              <Field name="year" label="预算年度" type="number" value={String(year)} />
              <Field name="amount" label="拨付金额（元）" />
              <Field name="reason" label="紧急事由" />
            </>}
            {kind === 'b2a' && <>
              <Field name="budget_id" label="B 类预算编号" />
              <Field name="year" label="预算年度" type="number" value={String(year)} />
              <Field name="release_amount" label="释放金额（元，等于年度预算）" />
              <Field name="milestone_evidence" label="里程碑证据（至少 10 字）" />
            </>}
            {kind === 'correction' && <>
              <Field name="original_id" label="原入账事项编号" />
              <Field name="budget_id" label="订正预算编号" />
              <Field name="year" label="预算年度" type="number" value={String(year)} />
              <Field name="delta" label="金额差额（元，可为负）" />
              <Field name="reason" label="订正原因" />
            </>}
            {kind === 'next-cycle' && <>
              <Field name="source_year" label="采集年度" type="number" value={search.get('year') || String(year - 1)} />
              <Field name="version_id" label="来源正式预算版本" value={search.get('version') || ''} />
              <Field name="center_id" label="中心编码" value={current?.center_id || ''} />
              <Field name="l1_code" label="建议一级科目" value={search.get('l1') || ''} />
              <Field name="l3_code" label="拟用明细科目" />
              <Field name="assignee_id" label="待办责任人用户编号" />
              <Field name="due_date" label="待办截止日期" type="date" />
            </>}
            {kind === 'consolidation' && <>
              <div className="md:col-span-2 rounded border border-finance-200 bg-finance-50 p-3 text-sm text-finance-800">
                本页出具管理试算表，供集团内部核对汇总、抵销和签发，不替代法定财务报表。
                请确认法人范围、科目映射、兑人民币汇率、内部交易抵销依据，以及编制人、财务复核人和管委会签发人互相分离。
              </div>
              <Field name="period" label="报表期间" type="month" />
              <Field name="scope" label="法人范围，逗号分隔" />
              <Field name="elimination_basis" label="内部交易抵销依据" value="内部交易抵销，以抵销凭证引用为据" />
              <Field name="signer_duty" label="签发责任" value="签发人不得与编制人、财务复核人为同一人" />
              <label className="block text-sm">科目映射（每行：原科目,试算科目；直接录入人民币试算表时可留空）
                <textarea name="account_map" rows={3} className="input-field mt-1 w-full font-mono" />
              </label>
              <label className="block text-sm">汇率（每行：币种,兑人民币汇率；人民币可省略）
                <textarea name="rates" rows={3} className="input-field mt-1 w-full font-mono" />
              </label>
              <label className="block text-sm">脱敏法人账套（每行：法人,凭证引用,原科目,币种,金额）。填写后不再使用下方试算表。
                <textarea name="ledger" rows={4} className="input-field mt-1 w-full font-mono" />
              </label>
              <label className="block text-sm">已换算为人民币的法人试算表（每行：法人,凭证引用,科目,余额）
                <textarea name="entities" rows={4} className="input-field mt-1 w-full font-mono" />
              </label>
              <label className="block text-sm">抵销分录（每行：凭证引用,科目,余额）
                <textarea name="eliminations" rows={4} className="input-field mt-1 w-full font-mono" />
              </label>
            </>}
            <Field name="evidence" label="依据或归档引用" />
          </div>
          <div className="flex gap-2">
            <button className="btn-primary" disabled={busy}>{kind === 'consolidation' ? '保存编制稿' : '提交会签'}</button>
            <button className="btn-secondary" type="button" onClick={() => setCreating(false)} disabled={busy}>取消</button>
          </div>
        </form>
      )}
      {kind === 'next-cycle' && (
        <section className="glass-card space-y-2 p-4" aria-label="分派待办">
          <h2 className="font-semibold">分派待办</h2>
          {tasks.length ? tasks.map(task => (
            <p key={task.id} className="text-sm">
              {task.source_path ? <Link className="text-finance-700 underline" to={task.source_path}>{task.title}</Link> : task.title}
              {task.due_date && ` · 截止 ${task.due_date}`}
              {task.reminder_sent ? ' · 已提醒，重试不会重复发送' : ''}
              {` · ${task.status}`}
            </p>
          )) : <p className="text-sm text-surface-500">暂无分派给当前账号的待办</p>}
        </section>
      )}
      {loading ? <p role="status" className="text-sm text-surface-500">加载中…</p> : (
        <section aria-label="流程记录" className="grid gap-2 md:grid-cols-2">
          {rows.length ? rows.map(row => (
            <button key={row.id} className="glass-card p-3 text-left" onClick={() => open(row.id)}>
              <span className="block font-semibold">{row.state}{row.overdue && ' · 已逾期'}</span>
              <span className="block text-sm text-surface-600">{String(row.source.initiative || row.source.budget || row.source.period || row.source.version_id)}</span>
              <span className="block text-xs text-surface-500">{row.id}</span>
            </button>
          )) : <EmptyState compact title="暂无记录" description="切换流程类型或新建一条会签" />}
        </section>
      )}
      {selected && (
        <section className="glass-card space-y-4 p-5" aria-label="事项详情">
          <div className="flex justify-between gap-2">
            <h2 className="font-semibold">{names[selected.kind]} · {selected.state}</h2>
            <button className="btn-secondary" onClick={() => select(undefined)}>关闭详情</button>
          </div>
          <p className="text-sm">发起人 {selected.author_id}
            {selected.reviewer_id && ` · 财务 ${selected.reviewer_id}`}
            {selected.signer_id && ` · 签认 ${selected.signer_id}`}
          </p>
          {selected.kind === 'consolidation' && (
            <p className="text-sm text-finance-800">用途：管理试算表，不是法定财务报表。历史期间可从左侧记录回查口径、汇总和抵销。</p>
          )}
          {selected.result?.adoption != null && <p className="text-sm">战略建议：{String(selected.result.adoption)}，责任人 {String(selected.result.assignee_id || '')}</p>}
          {selected.result?.original_version_id != null && (
            <p className="text-sm">原版本 {String(selected.result.original_version_id)} · 新版本 {String(selected.result.budget_version_id)} · 差额 {String(selected.result.delta)}</p>
          )}
          {selected.result?.report_id != null && (
            <Link to={`/report?report_id=${String(selected.result.report_id)}`} className="text-sm text-finance-700 underline">查看已发布管理试算表</Link>
          )}
          <details open><summary className="cursor-pointer font-medium">审批依据与测算</summary>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-surface-50 p-3 text-xs">{JSON.stringify(selected.source, null, 2)}</pre>
          </details>
          <details><summary className="cursor-pointer font-medium">原始提交材料</summary>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-surface-50 p-3 text-xs">{JSON.stringify(selected.request, null, 2)}</pre>
          </details>
          {selected.result && <details open><summary className="cursor-pointer font-medium">处理结果</summary>
            <pre className="whitespace-pre-wrap rounded bg-surface-50 p-3 text-xs">{JSON.stringify(selected.result, null, 2)}</pre>
          </details>}
          <ol className="space-y-1 text-sm" aria-label="处理历史">
            {selected.history?.map(entry => (
              <li key={entry.id}>{actions[entry.action]} · {entry.actor_id} · {entry.note} · {new Date(entry.created_at).toLocaleString()}</li>
            ))}
          </ol>
          {Boolean(selected.actions?.length) && (
            <div className="space-y-2">
              <label className="block text-sm">处理意见或结果凭证
                <textarea className="input-field mt-1 w-full" maxLength={500} value={note}
                  onChange={event => setNote(event.target.value)} />
              </label>
              <div className="flex flex-wrap gap-2">
                {selected.actions?.map(action => (
                  <button key={action} className="btn-secondary" disabled={busy || !note.trim()} onClick={() => decide(action)}>
                    {actions[action]}
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
