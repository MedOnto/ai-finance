import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import ReactECharts from 'echarts-for-react';
import { useNavigate } from 'react-router-dom';
import {
  AlertTriangle,
  TrendingUp,
  RefreshCw,
  Bot,
  Send,
  Target,
  Sparkles,
  Droplets,
  BarChart3,
  GitBranch,
  Wallet,
  Zap,
} from 'lucide-react';
import { dashboardApi, analysisApi, alertApi, strategicApi, insightsApi } from '../services/api';
import { useAppStore } from '../store';
import AnimatedNumber from '../components/ai/AnimatedNumber';
import InsightRail, { type InsightItem, type InsightPriority } from '../components/ai/InsightRail';
import CollapsibleSection from '../components/ui/CollapsibleSection';
import PageHeader from '../components/ui/PageHeader';
import EmptyState from '../components/ui/EmptyState';
import { CFODashboard, CenterLeadDashboard, ProductManagerDashboard, RoleSwitcher } from '../components/dashboard/RoleDashboards';

// ─── Helpers ─────────────────────────────────────────────────────────────

type DashboardRole = 'cfo' | 'center_lead' | 'product_manager';

function mapUserRoleToDashboard(role?: string): DashboardRole {
  if (role === 'admin' || role === 'cfo') return 'cfo';
  if (role === 'center_manager') return 'center_lead';
  return 'product_manager';
}

function getPersonalizedGreeting(user: any, criticalCount: number): { text: string; icon: string } {
  const hour = new Date().getHours();
  const name = user?.display_name || user?.username || '';

  let timeText: string;
  let icon: string;
  if (hour < 6) { timeText = '夜深了'; icon = '🌙'; }
  else if (hour < 9) { timeText = '早上好'; icon = '☀️'; }
  else if (hour < 12) { timeText = '上午好'; icon = '☀️'; }
  else if (hour < 14) { timeText = '中午好'; icon = '🌤️'; }
  else if (hour < 18) { timeText = '下午好'; icon = '🌤️'; }
  else if (hour < 22) { timeText = '晚上好'; icon = '🌙'; }
  else { timeText = '夜深了'; icon = '🌙'; }

  if (criticalCount > 0) {
    return { text: `${timeText}，${name}。今天有 ${criticalCount} 件急事需要你处理。`, icon: '⚡' };
  }
  if (hour > 20 || hour < 6) {
    return { text: `${timeText}，${name}。`, icon: '🌙' };
  }
  return { text: `${timeText}，${name}。`, icon };
}

type DecisionBriefItem = {
  id: string;
  rank: number;
  source: string;
  severity: 'red' | 'yellow' | 'orange';
  title: string;
  money_label: string;
  money_value: number;
  action: string;
  why: string;
  href: string;
  secondary_href?: string;
};

const BRIEF_TONE: Record<DecisionBriefItem['severity'], string> = {
  red: 'bg-alert-100 text-alert-700',
  orange: 'bg-warning-100 text-warning-700',
  yellow: 'bg-brand-100 text-brand-700',
};

// ─── Main Component ──────────────────────────────────────────────────────

export default function DashboardPage() {
  const navigate = useNavigate();
  const { user } = useAppStore();
  const [summary, setSummary] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [quickInput, setQuickInput] = useState('');
  const [analysisInsights, setAnalysisInsights] = useState<any[]>([]);
  const [trendData, setTrendData] = useState<any>(null);
  const [proactiveInsights, setProactiveInsights] = useState<any[]>([]);
  const [decisionBrief, setDecisionBrief] = useState<DecisionBriefItem[]>([]);
  const [dueReviews, setDueReviews] = useState<Array<{ alert_id: string; due_date: string; budget_name: string }>>([]);
  const [failedSources, setFailedSources] = useState<string[]>([]);
  const refreshId = useRef(0);
  const [activeStrategicCount, setActiveStrategicCount] = useState<number | null>(null);
  const budget = summary?.budget_summary;
  const budgetExecutionRate = budget?.total_budget > 0 ? budget.execution_rate : null;
  const canUseCfoView = user?.role === 'admin' || user?.role === 'cfo';

  // v8.0 角色化视图
  const [currentRole, setCurrentRole] = useState<DashboardRole>(() => {
    const saved = typeof window !== 'undefined' ? localStorage.getItem('dashboard_role') : null;
    return (saved as DashboardRole) || 'cfo';
  });

  useEffect(() => {
    if (!user?.role) return;
    const saved = typeof window !== 'undefined' ? localStorage.getItem('dashboard_role') : null;
    const mapped = mapUserRoleToDashboard(user.role);
    if (!saved) {
      setCurrentRole(mapped);
      return;
    }
    if (saved === 'cfo' && !canUseCfoView) {
      setCurrentRole(mapped);
      localStorage.setItem('dashboard_role', mapped);
    }
  }, [user?.role, canUseCfoView]);

  const handleRoleChange = useCallback((role: DashboardRole) => {
    if (role === 'cfo' && !canUseCfoView) return;
    setCurrentRole(role);
    if (typeof window !== 'undefined') {
      localStorage.setItem('dashboard_role', role);
    }
  }, [canUseCfoView]);

  const fetchData = useCallback(() => {
    const requestId = ++refreshId.current;
    setLoading(true);
    Promise.allSettled([
      dashboardApi.getOverview(),
      dashboardApi.getDecisionBrief(),
      alertApi.getDueReviews(),
    ]).then(results => {
      if (requestId !== refreshId.current) return;
      const [overview, brief, reviews] = results.map(result =>
        result.status === 'fulfilled' && result.value.success && result.value.data != null
      );
      const [overviewResult, briefResult, reviewsResult] = results;
      setSummary(overview && overviewResult.status === 'fulfilled' ? overviewResult.value.data : null);
      setDecisionBrief(brief && briefResult.status === 'fulfilled' ? briefResult.value.data?.items || [] : []);
      setDueReviews(reviews && reviewsResult.status === 'fulfilled' ? reviewsResult.value.data || [] : []);
      setFailedSources([
        ...(!overview ? ['财务概览'] : []),
        ...(!brief ? ['经营简报'] : []),
        ...(!reviews ? ['到期复核'] : []),
      ]);
      setLoading(false);
    });

    // Fetch analysis insights for AI insight cards
    analysisApi.getDashboard().then(res => {
      const data = res.data || {};
      const gapAnalyses = data.gap_analyses || [];
      const listAnalyses = data.list_analyses || [];
      const insights: any[] = [];

      if (gapAnalyses.length > 0) {
        const latest = gapAnalyses[0];
        if (latest.gap1 > 0) {
          insights.push({ type: 'gap', label: 'GAP1 目标差距', value: latest.gap1, detail: `当前预测低于年度目标 ${latest.gap1} 万元` });
        }
        if (latest.gap2 > 0) {
          insights.push({ type: 'gap', label: 'GAP2 执行差距', value: latest.gap2, detail: `预测与实际偏差 ${latest.gap2} 万元` });
        }
        if (latest.gap3 != null && Number(latest.gap3) !== 0) {
          insights.push({ type: 'gap', label: 'GAP3 预测变动', value: latest.gap3, detail: `预测较上期${latest.gap3 > 0 ? '上调' : '下调'} ${Math.abs(latest.gap3)} 万元` });
        }
      }

      const mustWin = listAnalyses.filter((l: any) => l.list_type === '必赢清单');
      const improve = listAnalyses.filter((l: any) => l.list_type === '改善清单');
      if (mustWin.length > 0) {
        insights.push({ type: 'list', label: '必赢清单', value: mustWin.length, detail: `${mustWin.length} 项战略核心科目需重点保障` });
      }
      if (improve.length > 0) {
        insights.push({ type: 'list', label: '改善清单', value: improve.length, detail: `${improve.length} 项非核心科目存在超支风险` });
      }

      setAnalysisInsights(insights);
    }).catch(() => setAnalysisInsights([]));

    strategicApi.getInitiatives({ status: 'active' }).then(res => {
      setActiveStrategicCount(res.success ? res.data?.length ?? null : null);
    }).catch(() => setActiveStrategicCount(null));

    analysisApi.getExecutionRates({}).then(async res => {
      const l1Code = res.data?.[0]?.l1_code;
      if (!res.success || !l1Code) {
        setTrendData(null);
        return;
      }
      const trend = await analysisApi.predictTrend({ l1_code: l1Code, months_ahead: 6 });
      setTrendData(trend.success && trend.data?.historical_data?.length ? trend.data : null);
    }).catch(() => setTrendData(null));
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  // Auto-refresh every 60 seconds
  useEffect(() => {
    const interval = setInterval(() => {
      fetchData();
    }, 60000);
    return () => clearInterval(interval);
  }, [fetchData]);

  // Fetch proactive insights (v6.0 新增)
  useEffect(() => {
    const fetchProactive = async () => {
      try {
        const res = await insightsApi.getActive();
        if (res.success) setProactiveInsights((res.data as any[]) || []);
      } catch {
        // 静默：不影响 Dashboard 主流程
      }
    };
    fetchProactive();
    const interval = setInterval(fetchProactive, 60000);
    return () => clearInterval(interval);
  }, []);

  const unifiedInsights: InsightItem[] = useMemo(() => {
    const items: InsightItem[] = [];
    if (summary?.pending_approvals > 0) {
      items.push({
        id: 'pending-approvals',
        priority: 'attention',
        title: `你有 ${summary.pending_approvals} 笔审批待处理`,
        summary: '在审批工作台查看待办。',
        action_url: '/approval',
      });
    }
    if (budgetExecutionRate != null && budgetExecutionRate < 50) {
      items.push({
        id: 'low-execution',
        priority: 'attention',
        title: `预算执行率为 ${budgetExecutionRate}%`,
        summary: '按累计核销金额与预算总额计算。',
        action_url: '/budget',
      });
    }
    return [
      ...items,
      ...proactiveInsights.map((it: any) => ({
        id: `proactive-${it.id}`,
        priority: (it.priority || 'info') as InsightPriority,
        title: it.title,
        summary: it.detail?.slice(0, 60) || '',
        action_url: it.action_url,
        action_label: it.action_label,
      })),
      ...analysisInsights.map((it: any, idx: number) => ({
        id: `analysis-${idx}`,
        priority: 'attention' as InsightPriority,
        title: it.label,
        summary: it.detail,
        action_url: '/analysis',
        action_label: '分析',
      })),
    ];
  }, [summary, budgetExecutionRate, proactiveInsights, analysisInsights]);

  const criticalCount = unifiedInsights.filter((i) => i.priority === 'critical').length;
  const briefCount = decisionBrief.length;
  const greeting = getPersonalizedGreeting(user, dueReviews.length);
  const { setAIContext } = useAppStore();

  // 序列化关键 ID 用于 effect 依赖（避免 array 引用变化导致无限循环）
  const insightFingerprint = unifiedInsights
    .filter((i) => i.priority === 'critical')
    .map((i) => i.id)
    .join(',');

  useEffect(() => {
    if (unifiedInsights.length === 0) return;
    const lastCritical = unifiedInsights.find((i) => i.priority === 'critical');
    setAIContext({
      lastTopic: lastCritical ? lastCritical.title : unifiedInsights[0].title,
      lastInsight: '',
      trackedItems: unifiedInsights.filter((i) => i.priority === 'critical').map((i) => i.id),
      lastUpdate: new Date().toISOString(),
    });
    // 仅在关键 ID 变化时触发，避免重复 setState
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [insightFingerprint]);

  const handleQuickSend = () => {
    if (!quickInput.trim()) return;
    navigate('/ai-agent', { state: { initialMessage: quickInput } });
  };

  if (loading) {
    return (
      <div className="flex flex-col items-center justify-center h-64 text-surface-400">
        <RefreshCw size={24} className="animate-spin" />
        <p className="mt-3 text-sm">正在加载财务数据…</p>
      </div>
    );
  }

  return (
    <div className="space-y-6 w-full min-w-0">
      <PageHeader
        size="compact"
        title={`${greeting.icon} ${greeting.text}`}
        description={
          failedSources.length > 0
            ? `${failedSources.join('、')}加载失败，请刷新重试。`
            : briefCount > 0
              ? `本周有 ${briefCount} 条经营事项可查看。`
              : criticalCount > 0
                ? `有 ${criticalCount} 件事项需关注。`
                : undefined
        }
        actions={
          <button onClick={fetchData} className="btn-ghost">
            <RefreshCw size={12} />
            刷新
          </button>
        }
      />

      <div className="rounded-xl border border-finance-200 bg-white overflow-hidden">
        <div className="flex items-center justify-between px-4 py-2 border-b border-finance-100 bg-finance-50/60">
          <h2 className="section-title">
            <Zap size={14} className="text-finance-600" />
            本周经营简报
          </h2>
          <span className="text-[10px] text-surface-400">
            {failedSources.includes('经营简报') ? '加载失败' : `${briefCount} 条经营事项`}
          </span>
        </div>
        {decisionBrief.length === 0 ? (
          <p className="px-4 py-6 text-xs text-surface-500 text-center">
            {failedSources.includes('经营简报') ? '经营简报暂时无法读取。' : '暂无经营事项。'}
          </p>
        ) : (
          <div className="divide-y divide-finance-50">
            {decisionBrief.map((item) => (
              <div key={item.id} className="flex items-start gap-3 px-4 py-3">
                <span className={`mt-0.5 text-[10px] font-bold px-1.5 py-0.5 rounded ${BRIEF_TONE[item.severity] || BRIEF_TONE.yellow}`}>
                  {item.rank}
                </span>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <p className="text-sm font-semibold text-finance-800">{item.title}</p>
                    <span className="text-sm font-display font-bold text-finance-700">{item.money_label}</span>
                  </div>
                  <p className="text-[11px] text-surface-500 mt-0.5 line-clamp-1">{item.why}</p>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => navigate(item.href)}
                    className="px-2.5 py-1 rounded-md text-[11px] font-medium bg-finance-600 text-white hover:bg-finance-700"
                  >
                    {item.action}
                  </button>
                  {item.secondary_href ? (
                    <button
                      type="button"
                      onClick={() => navigate(item.secondary_href!)}
                      className="px-2 py-1 rounded-md text-[11px] text-finance-600 hover:bg-finance-50"
                    >
                      影响面
                    </button>
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        )}
        {dueReviews.length > 0 && (
          <div className="space-y-2 border-t border-finance-100 px-4 py-3">
            <h3 className="text-xs font-semibold text-finance-800">到期复核</h3>
            {dueReviews.map(review => (
              <div key={review.alert_id} className="flex items-center justify-between gap-3 text-xs">
                <span>{review.budget_name} · 截止 {review.due_date}</span>
                <button type="button" className="btn-secondary"
                  onClick={() => navigate(`/alert?alert_id=${encodeURIComponent(review.alert_id)}`)}>
                  打开复核
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* ── 2. L1 决策层：4 KPI 卡（无渐变） ── */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <button onClick={() => navigate('/alert')} className="kpi-card text-left hover:border-alert-300 transition-colors group">
          <div className="flex items-center gap-1.5">
            <AlertTriangle size={13} className="text-alert-500" />
            <span className="text-xs text-surface-500 group-hover:text-alert-600">活跃预警</span>
          </div>
          <p className="text-2xl font-bold text-alert-600 font-display">
            {summary?.alert_count == null ? '暂无数据' : <AnimatedNumber value={summary.alert_count} />}
          </p>
        </button>
        <button onClick={() => navigate('/budget')} className="kpi-card text-left hover:border-brand-300 transition-colors group">
          <div className="flex items-center gap-1.5">
            <Target size={13} className="text-brand-500" />
            <span className="text-xs text-surface-500 group-hover:text-brand-600">预算执行率</span>
          </div>
          <p className="text-2xl font-bold text-brand-600 font-display">
            {budgetExecutionRate == null ? '暂无数据' : <AnimatedNumber value={budgetExecutionRate} suffix="%" />}
          </p>
        </button>
        <button onClick={() => navigate('/cashflow')} className="kpi-card text-left hover:border-finance-300 transition-colors group">
          <div className="flex items-center gap-1.5">
            <Droplets size={13} className="text-finance-500" />
            <span className="text-xs text-surface-500 group-hover:text-finance-600">现金流</span>
          </div>
          <p className="text-2xl font-bold text-finance-600 font-display">
            {summary?.cashflow_status === 'tight' ? '紧' : summary?.cashflow_status === 'risk' ? '⚠风险' : summary?.cashflow_status === 'normal' ? '正常' : '暂无数据'}
          </p>
        </button>
        <button onClick={() => navigate('/strategic')} className="kpi-card text-left hover:border-compliance-300 transition-colors group">
          <div className="flex items-center gap-1.5">
            <Sparkles size={13} className="text-compliance-500" />
            <span className="text-xs text-surface-500 group-hover:text-compliance-600">战略举措</span>
          </div>
          <p className="text-2xl font-bold text-compliance-600 font-display">
            {activeStrategicCount == null ? '暂无数据' : <AnimatedNumber value={activeStrategicCount} />}
          </p>
        </button>
      </div>

      {/* ── 3. 关键洞察（合并 3 处主动建议 → 1 个 InsightRail） ── */}
      <div>
        <div className="flex items-center justify-between mb-2">
          <h2 className="section-title">
            <Bot size={14} className="text-brand-500" />
            关键洞察
          </h2>
          <span className="text-[10px] text-surface-400">已合并去重</span>
        </div>
        <InsightRail
          insights={unifiedInsights}
          maxVisible={3}
          emptyMessage="暂无可展示的洞察"
          onAction={(it) => {
            if (it.action_url) navigate(it.action_url);
          }}
        />
      </div>

      {/* ── 4. 角色化视图（保留） ── */}
      <div className="surface-card">
        <div className="flex items-center justify-between mb-3">
          <h2 className="section-title">
            <Sparkles size={14} className="text-finance-600" />
            角色化决策视图
          </h2>
          <RoleSwitcher currentRole={currentRole} onChange={handleRoleChange} allowCfo={canUseCfoView} />
        </div>
        {currentRole === 'cfo' && <CFODashboard period={new Date().toISOString().slice(0, 7)} />}
        {currentRole === 'center_lead' && (
          <CenterLeadDashboard centerId={user?.center_id} period={new Date().toISOString().slice(0, 7)} />
        )}
        {currentRole === 'product_manager' && <ProductManagerDashboard />}
      </div>

      <div className="space-y-3">
        <CollapsibleSection title={trendData ? `${trendData.l1_code} 预算执行趋势预测` : '预算执行趋势预测'} icon={TrendingUp} badge="AI">
          {trendData ? (
            <ReactECharts
              option={{
                tooltip: { trigger: 'axis' },
                legend: { data: ['历史数据', '预测数据'], bottom: 0, textStyle: { fontSize: 11 } },
                grid: { left: 50, right: 20, top: 10, bottom: 40 },
                xAxis: {
                  type: 'category',
                  data: [
                    ...(trendData.historical_data || []).map((d: any) => d.period),
                    ...(trendData.predictions || []).map((d: any) => `+${d.month_offset}月`),
                  ],
                  axisLabel: { rotate: 30, fontSize: 10 },
                },
                yAxis: { type: 'value', name: '执行率(%)', nameTextStyle: { fontSize: 10 } },
                series: [
                  { name: '历史数据', type: 'line', data: (trendData.historical_data || []).map((d: any) => d.monthly_rate), lineStyle: { color: '#3b82f6' }, itemStyle: { color: '#3b82f6' } },
                  { name: '预测数据', type: 'line', data: (trendData.predictions || []).map((d: any) => d.predicted), lineStyle: { color: '#f59e0b', type: 'dashed' }, itemStyle: { color: '#f59e0b' } },
                ],
              }}
              style={{ height: '240px' }}
              notMerge={true}
              lazyUpdate={true}
              showLoading={!trendData}
            />
          ) : (
            <EmptyState compact description="暂无趋势数据" />
          )}
        </CollapsibleSection>

      </div>

      {/* ── 6. Quick Actions（2 个） ── */}
      <div className="flex items-center gap-2">
        <button onClick={() => navigate('/budget')} className="btn-secondary text-xs">
          <Wallet size={13} /> 预算
        </button>
        <button onClick={() => navigate('/analysis')} className="btn-secondary text-xs">
          <BarChart3 size={13} /> 分析
        </button>
        <button onClick={() => navigate('/report')} className="btn-secondary text-xs">
          <GitBranch size={13} /> 报告
        </button>
        <div className="ml-auto flex items-center gap-2 flex-1 max-w-md">
          <input
            type="text"
            value={quickInput}
            onChange={(e) => setQuickInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleQuickSend()}
            placeholder="问 AI：例如本月预算执行率如何？"
            className="flex-1 px-3 py-1.5 rounded-lg text-sm border border-surface-200 bg-white text-surface-700 placeholder:text-surface-400 outline-none focus:border-brand-400"
          />
          <button
            onClick={handleQuickSend}
            disabled={!quickInput.trim()}
            className="p-1.5 rounded-lg bg-brand-600 text-white hover:bg-brand-700 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            title="发送"
          >
            <Send size={14} />
          </button>
        </div>
      </div>
    </div>
  );
}
