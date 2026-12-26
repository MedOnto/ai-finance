/**
 * AlertClosureCard — 预警双签闭环卡
 * 业务响应 + 财务BP确认 完整流程可视化
 * 文档 §4.4.6 双签闭环确认流程
 */
import { useState, useEffect, useRef } from 'react';
import { Check, Clock, Loader2, Shield, User } from 'lucide-react';
import { clsx } from 'clsx';
import { useQueryClient } from '@tanstack/react-query';
import { alertApi, type TrialReviewOutcome } from '../../services/api';
import { useAppStore } from '../../store';
import RuleBadge from '../common/RuleBadge';

interface Props {
  alertId: string;
  alertLevel?: string;
  onUpdate?: () => void;
  trial?: boolean;
}

type AlertDetail = Awaited<ReturnType<typeof alertApi.getAlert>>['data'];
const yuan = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
const trialReviewLabels: Record<TrialReviewOutcome, string> = {
  resolved: '已恢复',
  follow_up: '继续跟进',
  data_pending: '数据待更新',
};

const LEVEL_RESPONSE_HOURS: Record<string, number> = {
  蓝色: 72,
  黄色: 48,
  橙色: 24,
  红色: 0,
};

function timeAgo(iso?: string): string {
  if (!iso) return '-';
  const diff = Date.now() - new Date(iso).getTime();
  if (diff < 60_000) return '刚刚';
  if (diff < 3600_000) return `${Math.floor(diff / 60_000)}分钟前`;
  if (diff < 86400_000) return `${Math.floor(diff / 3600_000)}小时前`;
  return `${Math.floor(diff / 86400_000)}天前`;
}

export default function AlertClosureCard({ alertId, alertLevel, onUpdate, trial = false }: Props) {
  const queryClient = useQueryClient();
  const [detail, setDetail] = useState<AlertDetail>();
  const [loadError, setLoadError] = useState('');
  const [loading, setLoading] = useState(true);
  const [respondText, setRespondText] = useState('');
  const [bpText, setBpText] = useState('');
  const reviewDateInput = useRef<HTMLInputElement>(null);
  const [reviewText, setReviewText] = useState('');
  const [reviewOutcome, setReviewOutcome] = useState<TrialReviewOutcome | ''>('');
  const [nextReviewDate, setNextReviewDate] = useState('');
  const [submitting, setSubmitting] = useState<'respond' | 'bp' | 'review' | null>(null);
  const addToast = useAppStore((s) => s.addToast);
  const user = useAppStore((s) => s.user);
  const isBp = user?.role === 'finance_bp';

  const fetchClosures = async () => {
    setLoading(true);
    setLoadError('');
    try {
      const res = await alertApi.getAlert(alertId);
      if (!res.success || !res.data) throw new Error(res.message || '未返回预警详情');
      setDetail(res.data);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : '预警详情加载失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (alertId) fetchClosures();
  }, [alertId]);

  const handleBusinessRespond = async () => {
    if (respondText.trim().length < 20) {
      addToast({ type: 'error', title: '响应内容过短', message: '业务整改方案内容不得少于20字(HR-013)' });
      return;
    }
    setSubmitting('respond');
    try {
      await alertApi.respond(alertId, {
        action_description: respondText,
      });
      addToast({ type: 'success', title: '业务响应已提交', message: '等待财务BP确认' });
      setRespondText('');
      await fetchClosures();
      void queryClient.invalidateQueries({ queryKey: ['inbox'] });
      onUpdate?.();
    } catch (e: any) {
      addToast({ type: 'error', title: '提交失败', message: e?.message });
    } finally {
      setSubmitting(null);
    }
  };

  const handleBpConfirm = async () => {
    if (bpText.trim().length < 10) {
      addToast({ type: 'error', title: '确认意见过短', message: 'BP确认意见不得少于10字' });
      return;
    }
    setSubmitting('bp');
    try {
      await alertApi.confirmClosure(alertId, {
        comment: bpText,
        review_due_date: reviewDateInput.current?.value || undefined,
      });
      addToast({ type: 'success', title: '财务BP已确认', message: trial ? '复核日期已记录' : '预警双签完成，已闭环' });
      setBpText('');
      await fetchClosures();
      void queryClient.invalidateQueries({ queryKey: ['inbox'] });
      onUpdate?.();
    } catch (e: any) {
      addToast({ type: 'error', title: '确认失败', message: e?.message });
    } finally {
      setSubmitting(null);
    }
  };

  const handleReview = async () => {
    setSubmitting('review');
    try {
      const trialInput = trial && detail?.budget_review && reviewOutcome ? {
        due_date: detail.budget_review.due_date,
        outcome: reviewOutcome,
        next_due_date: nextReviewDate || undefined,
      } : undefined;
      await alertApi.completeBudgetReview(alertId, reviewText.trim(), trialInput);
      setReviewText('');
      setReviewOutcome('');
      setNextReviewDate('');
      await fetchClosures();
      void queryClient.invalidateQueries({ queryKey: ['inbox'] });
      onUpdate?.();
      addToast({ type: 'success', title: '到期复核已记录' });
    } catch (error) {
      addToast({ type: 'error', title: '复核失败', message: error instanceof Error ? error.message : undefined });
    } finally {
      setSubmitting(null);
    }
  };

  const latest = detail?.closures?.[0];
  const isBusinessDone = !!latest?.business_responder;
  const isBpDone = !!latest?.bp_confirmer;
  const isClosed = detail?.alert_status === '已闭环';
  const canRespond = (!trial || user?.role === 'dept_head')
    && ['开放', '响应中', '已升级'].includes(detail?.alert_status || '');
  const canConfirm = isBp && latest?.closure_status === '待BP确认'
    && ![user?.user_id, user?.username, user?.display_name].some(actor => actor === latest.business_responder);
  const hours = detail?.response_hours ?? LEVEL_RESPONSE_HOURS[alertLevel || detail?.alert_level || '蓝色'] ?? 72;
  const review = detail?.budget_review;
  const actual = detail?.trial_actual;

  return (
    <div className="rounded-xl border border-surface-200 bg-gradient-to-br from-white to-finance-50/30 overflow-hidden">
      {/* Header */}
      <div className="px-4 py-3 border-b border-surface-200/60 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Shield size={14} className="text-finance-600" />
          <span className="text-xs font-semibold text-finance-700">双签闭环</span>
          <span className="text-[10px] text-surface-400">HR-013</span>
        </div>
        <div className="flex items-center gap-1.5">
          {trial && review ? (
            <span className={review.reviewed_at ? 'badge-green text-[10px]' : 'badge-amber text-[10px]'}>
              {review.reviewed_at ? '已复核' : detail?.review_due ? '待财务 BP 复核' : '待到期复核'}
            </span>
          ) : isClosed ? (
            <span className="badge-green text-[10px]">✓ 已闭环</span>
          ) : (
            <span className="badge-amber text-[10px]">⏳ 进行中</span>
          )}
        </div>
      </div>

      {loading ? (
        <div className="p-6 text-center text-surface-400 text-xs">
          <Loader2 size={20} className="mx-auto mb-2 animate-spin text-finance-500" />
          加载闭环状态…
        </div>
      ) : loadError ? (
        <div role="alert" className="p-4 text-xs text-alert-700">
          {loadError} <button type="button" className="underline" onClick={fetchClosures}>重试</button>
        </div>
      ) : (
        <div className="p-4 space-y-4">
          <div className="space-y-1 text-xs text-surface-700">
            <p>{detail?.alert_type} · {detail?.alert_status}</p>
            {detail?.budget_id && <p className={trial ? 'text-base font-semibold text-finance-800' : undefined}>{detail.budget_name || detail.budget_id}</p>}
            {detail?.response_deadline && <p>响应截止 {detail.response_deadline.replace('T', ' ').slice(0, 16)}</p>}
            {!trial && detail?.supports_budget_review && (
              <p>触发时累计核销 {yuan.format(Number(detail.trigger_value))} / 年度预算 {yuan.format(Number(detail.threshold_value))}</p>
            )}
          </div>

          {trial && detail?.supports_budget_review && (
            <dl className="grid gap-px overflow-hidden rounded-lg border border-surface-200 bg-surface-200 text-sm sm:grid-cols-2">
              <div className="bg-white p-3">
                <dt className="font-medium text-finance-800">触发时</dt>
                <dd className="mt-1 tabular-nums">累计核销 {yuan.format(Number(detail.trigger_value))}</dd>
                <dd className="tabular-nums text-surface-600">年度预算 {yuan.format(Number(detail.threshold_value))}</dd>
              </div>
              <div className="bg-white p-3">
                <dt className="font-medium text-finance-800">最新对账</dt>
                {actual ? (
                  <>
                    <dd className="mt-1 tabular-nums">累计核销 {yuan.format(Number(actual.used_amount))}</dd>
                    <dd className="tabular-nums text-surface-600">年度预算 {yuan.format(Number(actual.annual_amount))}</dd>
                    <dd className="mt-1 text-xs text-surface-600">{actual.as_of} · {actual.source}</dd>
                  </>
                ) : <dd className="mt-1 text-surface-600">暂无已对账数据</dd>}
                {detail.review_due && !actual?.fresh_for_review && (
                  <dd className="mt-2 text-xs text-warning-700">
                    等待复核日或之后的对账数据。 <button type="button" className="underline" onClick={fetchClosures}>刷新对账</button>
                  </dd>
                )}
              </div>
            </dl>
          )}
          {/* 时间线 */}
          <div className="relative pl-7 space-y-4">
            {/* 业务响应节点 */}
            <div className="relative">
              <div
                className={clsx(
                  'absolute -left-7 top-0 w-5 h-5 rounded-full flex items-center justify-center text-white text-[10px] font-bold',
                  isBusinessDone ? 'bg-compliance-500' : 'bg-surface-300'
                )}
              >
                {isBusinessDone ? <Check size={10} /> : '1'}
              </div>
              <div className="text-[10px] text-surface-400 mb-0.5">业务响应</div>
              {isBusinessDone ? (
                <div className="space-y-1">
                  <div className="flex items-center gap-1.5 text-xs text-finance-700">
                    <User size={10} />
                    <span className="font-medium">{latest?.business_responder}</span>
                    <span className="text-[10px] text-surface-400">
                      {timeAgo(latest?.business_response_at)}
                    </span>
                  </div>
                  <p className="text-[11px] text-surface-600 bg-white rounded p-2 border border-surface-100">
                    {latest?.business_response}
                  </p>
                </div>
              ) : (
                <div className="text-[11px] text-warning-600 bg-warning-50 rounded p-2 border border-warning-200/60 flex items-start gap-1.5">
                  <Clock size={12} className="mt-0.5 flex-shrink-0" />
                  <div>
                    <div className="font-medium">等待业务响应</div>
                    <div className="text-[10px] text-warning-500">
                      响应时限：{hours === 0 ? '即时' : `${hours}小时`}
                    </div>
                  </div>
                </div>
              )}
            </div>

            {/* 财务BP确认节点 */}
            <div className="relative">
              <div
                className={clsx(
                  'absolute -left-7 top-0 w-5 h-5 rounded-full flex items-center justify-center text-white text-[10px] font-bold',
                  isBpDone ? 'bg-compliance-500' : isBusinessDone ? 'bg-warning-400' : 'bg-surface-300'
                )}
              >
                {isBpDone ? <Check size={10} /> : '2'}
              </div>
              <div className="text-[10px] text-surface-400 mb-0.5">财务BP确认</div>
              {isBpDone ? (
                <div className="space-y-1">
                  <div className="flex items-center gap-1.5 text-xs text-finance-700">
                    <User size={10} />
                    <span className="font-medium">{latest?.bp_confirmer}</span>
                    <span className="text-[10px] text-surface-400">
                      {timeAgo(latest?.bp_confirmation_at)}
                    </span>
                  </div>
                  <p className="text-[11px] text-surface-600 bg-white rounded p-2 border border-surface-100">
                    {latest?.bp_confirmation}
                  </p>
                </div>
              ) : isBusinessDone ? (
                <div className="text-[11px] text-warning-600 bg-warning-50 rounded p-2 border border-warning-200/60 flex items-start gap-1.5">
                  <Clock size={12} className="mt-0.5 flex-shrink-0" />
                  <div>等待财务BP确认（双签前不可关闭）</div>
                </div>
              ) : (
                <div className="text-[11px] text-surface-400 italic">
                  需业务响应完成后才能确认
                </div>
              )}
            </div>
          </div>

          {/* 操作区 */}
          {!isClosed && ((!isBusinessDone && canRespond) || canConfirm) && (
            <div className="border-t border-surface-200/60 pt-3 space-y-3">
              {!isBusinessDone && canRespond && (
                <div>
                  <label className="text-[10px] font-semibold text-finance-700 mb-1 flex items-center gap-1">
                    <span>业务整改方案</span>
                    <RuleBadge rule_id="HR-013" size="xs" />
                  </label>
                  <textarea
                    value={respondText}
                    onChange={e => setRespondText(e.target.value)}
                    placeholder="原因分析 + 已采取措施 + 预期关闭时间（≥20字）"
                    className="w-full min-h-[60px] px-2 py-1.5 rounded border border-surface-200 bg-white text-xs focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500 resize-y"
                  />
                  <button
                    onClick={handleBusinessRespond}
                    disabled={submitting === 'respond'}
                    className="mt-1.5 w-full flex items-center justify-center gap-1 py-1.5 rounded-lg bg-finance-600 text-white text-xs font-medium hover:bg-finance-700 disabled:opacity-50"
                  >
                    {submitting === 'respond' ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                    提交业务响应
                  </button>
                </div>
              )}
              {canConfirm && (
                <div>
                  <label className="text-[10px] font-semibold text-finance-700 mb-1 flex items-center gap-1">
                    <span>财务BP确认意见</span>
                    <RuleBadge rule_id="HR-005" size="xs" />
                  </label>
                  <textarea
                    value={bpText}
                    onChange={e => setBpText(e.target.value)}
                    placeholder="确认整改方案合理性（≥10字）"
                    className="w-full min-h-[50px] px-2 py-1.5 rounded border border-surface-200 bg-white text-xs focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500 resize-y"
                  />
                  {detail?.supports_budget_review && (
                    <label className="mt-2 block text-[11px] text-finance-700">
                      到期复核日期（留空为确认后 7 天）
                      <input type="date" ref={reviewDateInput}
                        className="mt-1 block rounded border border-surface-200 p-1" />
                    </label>
                  )}
                  <button
                    onClick={handleBpConfirm}
                    disabled={submitting === 'bp'}
                    className="mt-1.5 w-full flex items-center justify-center gap-1 py-1.5 rounded-lg bg-compliance-600 text-white text-xs font-medium hover:bg-compliance-700 disabled:opacity-50"
                  >
                    {submitting === 'bp' ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                    {trial ? '确认整改并安排复核' : 'BP确认 → 双签闭环'}
                  </button>
                </div>
              )}
            </div>
          )}

          {isClosed && (
            <div className="border-t border-surface-200/60 pt-3 text-[11px] text-compliance-700 flex items-center gap-1.5 bg-compliance-50 rounded p-2">
              <Check size={12} />
              <span>{trial && review ? '业务整改与财务确认已记录' : `双签完成，预警已闭环（存档 ≥${latest?.retention_period ?? 3} 年）`}</span>
            </div>
          )}
          {review && (
            <section className="space-y-2 border-t border-surface-200 pt-3 text-xs text-surface-700">
              <h3 className="font-semibold text-finance-700">到期复核 · {review.due_date}</h3>
              <p>{review.reviewed_at ? '已复核' : detail?.review_due ? '已到期，待财务BP复核' : '待到期'}</p>
              {review.reviewed_at && <p>复核人 {review.reviewed_by} · {review.reviewed_at.replace('T', ' ').slice(0, 16)}</p>}
              {!trial && (review.reviewed_at ? review.observed_used_amount : detail?.current_used_amount) != null && (
                <p>
                  {review.reviewed_at ? '复核时' : '当前'}累计核销 {yuan.format(Number(
                    review.reviewed_at ? review.observed_used_amount : detail?.current_used_amount
                  ))} / 原预警阈值 {yuan.format(Number(detail?.threshold_value))}
                </p>
              )}
              {review.conclusion && <p className="whitespace-pre-wrap">{review.conclusion}</p>}
              {trial && !!detail?.review_history?.length && (
                <div className="space-y-2">
                  <h4 className="font-medium">复核历史</h4>
                  {detail.review_history.map(entry => (
                    <div className="rounded border border-surface-200 p-2" key={entry.due_date}>
                      <p>{trialReviewLabels[entry.outcome]} · {entry.reviewed_at.replace('T', ' ').slice(0, 16)} · {entry.reviewed_by}</p>
                      {entry.actual_date && <p>对账日 {entry.actual_date} · 累计核销 {yuan.format(Number(entry.observed_used_amount))}</p>}
                      <p className="whitespace-pre-wrap">{entry.conclusion}</p>
                      {entry.next_due_date && <p>下次复核 {entry.next_due_date}</p>}
                    </div>
                  ))}
                </div>
              )}
              {detail?.review_due && isBp && (
                <div className="space-y-2">
                  {trial && (
                    <>
                      <label className="block">
                        复核结果
                        <select value={reviewOutcome} onChange={e => setReviewOutcome(e.target.value as TrialReviewOutcome | '')}
                          className="mt-1 block w-full rounded border border-surface-200 p-2">
                          <option value="">请选择</option>
                          <option value="resolved" disabled={!actual?.fresh_for_review || Number(actual.used_amount) > Number(actual.annual_amount)}>已恢复</option>
                          <option value="follow_up" disabled={!actual?.fresh_for_review}>继续跟进</option>
                          <option value="data_pending">数据待更新</option>
                        </select>
                      </label>
                      {reviewOutcome && reviewOutcome !== 'resolved' && (
                        <label className="block">
                          下一次复核日期
                          <input type="date" value={nextReviewDate} onChange={e => setNextReviewDate(e.target.value)}
                            className="mt-1 block rounded border border-surface-200 p-2" />
                        </label>
                      )}
                    </>
                  )}
                  <label className="block">
                    复核结论与后续安排
                    <textarea value={reviewText} onChange={e => setReviewText(e.target.value)}
                      className="mt-1 block w-full rounded border border-surface-200 p-2" rows={3} />
                  </label>
                  <button type="button" className="btn-primary" onClick={handleReview}
                    disabled={!reviewText.trim() || submitting === 'review' || (trial && (!reviewOutcome || (reviewOutcome !== 'resolved' && !nextReviewDate)))}>记录复核</button>
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </div>
  );
}
