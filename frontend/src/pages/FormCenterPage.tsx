import { useEffect, useState } from 'react';
import { formApi } from '../services/api';
import { useAppStore } from '../store';
import PageHeader from '../components/ui/PageHeader';
import EmptyState from '../components/ui/EmptyState';
import InlineAlert from '../components/ui/InlineAlert';

type Field = string | { key?: string; name?: string; label?: string; required?: boolean };
type Template = {
  form_code: string; form_name: string; category: string; description?: string;
  fields?: Field[]; is_active: boolean;
};
type Submission = {
  submission_id: string; form_code: string; form_name: string; status: string;
  submitter_id: string; submitter_name: string; submitted_at: string;
  review_comment?: string; field_values: Record<string, string>;
  history?: { id: number; actor_id: string; action: string; comment: string; created_at: string; field_values?: Record<string, string> }[];
};

const categories: Record<string, string> = {
  budget: '预算', expense: '报销', alert: '预警', analysis: '分析', pdca: 'PDCA', report: '报表', cycle: '循环',
};

export default function FormCenterPage() {
  const user = useAppStore(state => state.user);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [tab, setTab] = useState<'templates' | 'history'>('templates');
  const [category, setCategory] = useState('');
  const [template, setTemplate] = useState<Template>();
  const [record, setRecord] = useState<Submission>();
  const [values, setValues] = useState<Record<string, string>>({});
  const [comment, setComment] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const fetchData = async () => {
    setError('');
    setLoading(true);
    try {
      if (tab === 'templates') {
        const response = await formApi.getTemplates();
        setTemplates(response.data || []);
      } else {
        const response = await formApi.getSubmissions();
        setSubmissions(response.data || []);
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : '加载失败');
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => { void fetchData(); }, [tab]);

  const openRecord = async (id: string) => {
    setError('');
    setBusy(true);
    try {
      const response = await formApi.getSubmission(id);
      const data: Submission = response.data;
      setRecord(data);
      setComment('');
      setValues(data.field_values || {});
      if (data.status === '已驳回' && data.submitter_id === user?.user_id) {
        const result = await formApi.getTemplate(data.form_code);
        setTemplate(result.data);
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : '读取表单失败');
    } finally {
      setBusy(false);
    }
  };

  const save = async (action?: '通过' | '退回') => {
    setError('');
    setBusy(true);
    try {
      if (record) {
        if (action) await formApi.review(record.submission_id, action, comment);
        else await formApi.resubmit(record.submission_id, values);
        setTemplate(undefined);
        await openRecord(record.submission_id);
        const result = await formApi.getSubmissions();
        setSubmissions(result.data || []);
      } else if (template) {
        const result = await formApi.submitForm({ form_code: template.form_code, field_values: values });
        setTemplate(undefined);
        setTab('history');
        await openRecord(result.data.submission_id);
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  const canReview = record?.status === '已提交' && record.submitter_id !== user?.user_id
    && ['finance_bp', 'cfo', 'admin'].includes(user?.role || '');
  const visibleTemplates = templates.filter(item => !category || item.category === category);

  return (
    <div className="space-y-6">
      <PageHeader title="表单中心" description="标准表单模板与填报记录" />
      <div className="flex flex-wrap items-center gap-3">
        <div className="tab-bar">
          <button className={`tab-item ${tab === 'templates' ? 'tab-item-active' : ''}`} onClick={() => setTab('templates')}>表单模板</button>
          <button className={`tab-item ${tab === 'history' ? 'tab-item-active' : ''}`} onClick={() => setTab('history')}>填报记录</button>
        </div>
        {tab === 'templates' && (
          <select aria-label="表单分类" className="input-field" value={category} onChange={event => setCategory(event.target.value)}>
            <option value="">全部分类</option>
            {Object.entries(categories).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        )}
      </div>
      {error && !template && !record && (
        <InlineAlert
          action={<button className="btn-secondary" onClick={fetchData}>重试</button>}
        >
          {error}
        </InlineAlert>
      )}
      {loading && <p role="status" className="loading-state">加载中…</p>}
      {!loading && (!error || template || record) && (
        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
          {tab === 'templates' ? (
            visibleTemplates.length ? visibleTemplates.map(item => (
              <button key={item.form_code} className="glass-card p-4 text-left hover:border-finance-200 transition-colors" onClick={() => {
                setError(''); setTemplate(item); setRecord(undefined); setValues({});
              }}>
                <span className="block font-semibold text-finance-800">{item.form_name}</span>
                <span className="text-sm text-surface-500">{item.form_code} · {categories[item.category] || item.category}</span>
              </button>
            )) : (
              <div className="col-span-full">
                <EmptyState title="暂无表单模板" description="当前分类下还没有可用模板" />
              </div>
            )
          ) : (
            submissions.length ? submissions.map(item => (
              <button key={item.submission_id} disabled={busy} className="glass-card p-4 text-left hover:border-finance-200 transition-colors" onClick={() => openRecord(item.submission_id)}>
                <span className="block font-semibold text-finance-800">{item.form_name} · {item.status}</span>
                <span className="text-sm text-surface-500">{item.submitter_name} · {item.submission_id}</span>
              </button>
            )) : (
              <div className="col-span-full">
                <EmptyState title="暂无填报记录" description="提交表单后会显示在这里" />
              </div>
            )
          )}
        </div>
      )}
      {(template || record) && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/30 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="form-title" className="glass-card max-h-[85vh] w-full max-w-xl space-y-4 overflow-auto bg-white p-6">
            <header className="flex justify-between gap-4">
              <h2 id="form-title" className="text-lg font-semibold">{template?.form_name || record?.form_name}</h2>
              <button className="btn-secondary" disabled={busy} onClick={() => { setRecord(undefined); setTemplate(undefined); setError(''); }}>关闭</button>
            </header>
            {error && <p role="alert" className="text-alert-700">{error}</p>}
            {record && (
              <>
                <p>{record.submitter_name} · {record.status} · {record.submission_id}</p>
                {record.review_comment && <p>{record.review_comment}</p>}
                {!template && <dl>{Object.entries(record.field_values || {}).map(([key, value]) => (
                  <div key={key} className="flex gap-4 py-1"><dt className="font-medium">{key}</dt><dd>{String(value ?? '')}</dd></div>
                ))}</dl>}
                <details className="rounded border p-3">
                  <summary className="cursor-pointer font-medium">处理历史</summary>
                  {record.history?.length ? <ol className="space-y-3 pt-3">{record.history.map(event => (
                    <li key={event.id}>
                      <p>{event.action} · {event.actor_id} · {new Date(event.created_at).toLocaleString()}</p>
                      {event.comment && <p className="text-sm">{event.comment}</p>}
                      {event.field_values && <dl>{Object.entries(event.field_values).map(([key, value]) => (
                        <div key={key} className="flex gap-3 text-sm"><dt>{key}</dt><dd>{String(value ?? '')}</dd></div>
                      ))}</dl>}
                    </li>
                  ))}</ol> : <p className="pt-2 text-sm">暂无过程记录</p>}
                </details>
              </>
            )}
            {template && (
              <form className="space-y-3" onSubmit={event => { event.preventDefault(); void save(); }}>
                {template.description && <p>{template.description}</p>}
                <p className="text-sm text-surface-600">此处留存填报与审核记录。预算授予、报销核销和付款登记请在对应业务页面办理。</p>
                {(template.fields || []).map(field => {
                  const key = typeof field === 'string' ? field : field.key || field.name || field.label;
                  const label = typeof field === 'string' ? field : field.label || key;
                  const required = typeof field === 'string' || Boolean(field.required);
                  return key && (
                    <label key={key} className="block">
                      {label}{required && '（必填）'}
                      <input className="input-field w-full" required={required} disabled={!template.is_active || busy}
                        value={values[key] || ''} onChange={event => setValues({ ...values, [key]: event.target.value })} />
                    </label>
                  );
                })}
                {template.is_active ? <button className="btn-primary" disabled={busy}>{record ? '重新提交' : '提交表单'}</button> : <p>模板已停用</p>}
              </form>
            )}
            {canReview && (
              <div className="space-y-2">
                <label className="block">审核意见<textarea className="input-field w-full" value={comment} onChange={event => setComment(event.target.value)} /></label>
                <div className="flex gap-2">
                  <button className="btn-primary" disabled={busy} onClick={() => save('通过')}>通过</button>
                  <button className="btn-secondary" disabled={busy || !comment.trim()} onClick={() => save('退回')}>退回修改</button>
                </div>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
