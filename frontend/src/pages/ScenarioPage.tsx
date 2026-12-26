import { Link } from 'react-router-dom';
import { useState, useEffect } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import ReactECharts from 'echarts-for-react';
import {
  SlidersHorizontal,
  Zap,
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  Plus,
  GitCompare,
  Info,
  ShieldAlert,
  Clock,
} from 'lucide-react';
import { clsx } from 'clsx';
import { useAppStore } from '../store';
import { scenarioApi } from '../services/api';
import Pagination from '../components/Pagination';
import CrossPeriodImpactChart from '../components/scenario/CrossPeriodImpactChart';
import PageHeader from '../components/ui/PageHeader';

const TABS = ['情景管理', '弹性调整', '压力测试', '紧急调拨'] as const;

// ── v9.0 C: MOCK 数据已废弃，全部接后端 API 真实数据 ──

const TYPE_MAP: Record<string, { label: string; cls: string }> = {
  '乐观': { label: '乐观', cls: 'badge-green' },
  '基准': { label: '基准', cls: 'badge-blue' },
  '悲观': { label: '悲观', cls: 'badge-red' },
  '压力测试': { label: '压力测试', cls: 'badge-amber' },
};

function formatWan(n: number): string {
  if (Math.abs(n) >= 10000) return `${(n / 10000).toFixed(1)}万`;
  return n.toLocaleString();
}

export default function ScenarioPage() {
  const [activeTab, setActiveTab] = useState<typeof TABS[number]>('情景管理');
  const [loading, setLoading] = useState(true);
  const addToast = useAppStore((s) => s.addToast);

  // Tab 1 state
  const [scenarios, setScenarios] = useState<any[]>([]);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [createForm, setCreateForm] = useState({ name: '', scenario_type: '基准', assumptions: '{}', period: String(new Date().getFullYear()) });
  const [selectedForCompare, setSelectedForCompare] = useState<Set<number>>(new Set());
  const [comparisonData, setComparisonData] = useState<any>(null);
  const [currentPage, setCurrentPage] = useState(1);
  const [pageSize] = useState(5);

  // Tab 2 state
  const [elasticForm, setElasticForm] = useState({ budget_id: '', actual_volume: 0 });
  const [elasticResult, setElasticResult] = useState<any>(null);

  // Tab 3 state
  const [stressScenarioId, setStressScenarioId] = useState('');
  const [stressResult, setStressResult] = useState<any>(null);

  const fetchScenarios = async () => {
    try {
      const res = await scenarioApi.list();
      setScenarios(Array.isArray(res.data) ? res.data : []);
    } catch {
      // v9.0 C: 不再回退到 MOCK
      setScenarios([]);
      addToast({ type: 'warning', title: '情景服务暂不可用', message: '请检查后端连接或稍后重试' });
    }
  };

  useEffect(() => {
    const init = async () => {
      setLoading(true);
      await fetchScenarios();
      setLoading(false);
    };
    init();
  }, []);

  const handleCreateScenario = async () => {
    if (!createForm.name.trim()) {
      addToast({ type: 'error', title: '创建失败', message: '请输入情景名称' });
      return;
    }
    let assumptionsObj: Record<string, unknown> = {};
    try {
      assumptionsObj = JSON.parse(createForm.assumptions || '{}');
    } catch {
      addToast({ type: 'error', title: '创建失败', message: '假设条件JSON格式错误' });
      return;
    }
    try {
      await scenarioApi.create({ name: createForm.name, scenario_type: createForm.scenario_type, assumptions: assumptionsObj, period: createForm.period });
      addToast({ type: 'success', title: '创建成功', message: `情景"${createForm.name}"已创建` });
      setShowCreateForm(false);
      setCreateForm({ name: '', scenario_type: '基准', assumptions: '{}', period: String(new Date().getFullYear()) });
      fetchScenarios();
    } catch (error: any) {
      addToast({ type: 'error', title: '创建失败', message: error.message });
    }
  };

  const handleCompare = async () => {
    if (selectedForCompare.size < 2) {
      addToast({ type: 'error', title: '对比失败', message: '请至少选择2个情景进行对比' });
      return;
    }
    try {
      const res = await scenarioApi.compare(Array.from(selectedForCompare));
      setComparisonData(res.data);
    } catch {
      setComparisonData(null);
      addToast({ type: 'warning', title: '对比服务暂不可用', message: '请检查后端连接' });
    }
  };

  const handleElasticAdjust = async () => {
    if (!elasticForm.budget_id.trim()) {
      addToast({ type: 'error', title: '调整失败', message: '请输入预算ID' });
      return;
    }
    try {
      const res = await scenarioApi.elasticAdjustment({ budget_id: elasticForm.budget_id, actual_volume: elasticForm.actual_volume });
      setElasticResult(res.data);
    } catch {
      setElasticResult(null);
      addToast({ type: 'warning', title: '弹性调整服务暂不可用', message: '请检查后端连接' });
    }
  };

  const handleStressTest = async () => {
    if (!stressScenarioId) {
      addToast({ type: 'error', title: '测试失败', message: '请选择情景' });
      return;
    }
    try {
      const res = await scenarioApi.stressTest({ scenario_id: Number(stressScenarioId) });
      setStressResult(res.data);
    } catch {
      setStressResult(null);
      addToast({ type: 'warning', title: '压力测试服务暂不可用', message: '请检查后端连接' });
    }
  };

  const toggleCompareSelect = (id: number) => {
    setSelectedForCompare(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    setComparisonData(null);
  };

  if (loading && scenarios.length === 0) {
    return <div className="loading-state">加载中...</div>;
  }

  const pagedScenarios = scenarios.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const scenarioTotalPages = Math.max(1, Math.ceil(scenarios.length / pageSize));

  return (
    <div className="space-y-6">
      <PageHeader
        title="情景规划"
        description={
          <>
            <Link to="/financial-workflows?kind=reserve" className="page-link">紧急储备拨付会签</Link>
            <p>多情景预算与弹性调整</p>
          </>
        }
        actions={
          <button onClick={fetchScenarios} className="btn-primary">
            <RefreshCw size={14} /> 刷新数据
          </button>
        }
      />

      <div className="glass-card">
        <div className="card-tabs">
          {TABS.map(tab => (
            <button
              key={tab}
              onClick={() => setActiveTab(tab)}
              className={clsx('card-tab', activeTab === tab && 'card-tab-active')}
            >
              {tab}
              {activeTab === tab && (
                <motion.div
                  layoutId="scenarioTab"
                  className="absolute bottom-0 left-0 right-0 h-0.5 bg-finance-600"
                  transition={{ type: 'spring', stiffness: 500, damping: 30 }}
                />
              )}
            </button>
          ))}
        </div>

        <div className="p-5">
          <AnimatePresence mode="wait">
            {/* ── Tab 1: 情景管理 ── */}
            {activeTab === '情景管理' && (
              <motion.div
                key="scenario-mgmt"
                initial={{ opacity: 0, y: 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4 }}
                transition={{ duration: 0.15 }}
                className="space-y-5"
              >
                {/* Create scenario */}
                <div className="flex items-center gap-3">
                  <button onClick={() => setShowCreateForm(!showCreateForm)} className="btn-primary">
                    <Plus size={14} /> 新建情景
                  </button>
                  <button onClick={handleCompare} className="btn-secondary" disabled={selectedForCompare.size < 2}>
                    <GitCompare size={14} /> 对比选中 ({selectedForCompare.size})
                  </button>
                </div>

                <AnimatePresence>
                  {showCreateForm && (
                    <motion.div
                      initial={{ opacity: 0, height: 0 }}
                      animate={{ opacity: 1, height: 'auto' }}
                      exit={{ opacity: 0, height: 0 }}
                      transition={{ duration: 0.2 }}
                      className="overflow-hidden"
                    >
                      <div className="glass-card-static p-5 space-y-4">
                        <h3 className="text-sm font-semibold text-surface-700">创建新情景</h3>
                        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                          <div>
                            <label className="block text-sm text-surface-600 mb-1">情景名称</label>
                            <input
                              type="text"
                              value={createForm.name}
                              onChange={e => setCreateForm(f => ({ ...f, name: e.target.value }))}
                              placeholder="输入情景名称"
                              className="w-full px-3 py-2 rounded-xl border border-surface-200 bg-white text-sm focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500"
                            />
                          </div>
                          <div>
                            <label className="block text-sm text-surface-600 mb-1">情景类型</label>
                            <select
                              value={createForm.scenario_type}
                              onChange={e => setCreateForm(f => ({ ...f, scenario_type: e.target.value }))}
                              className="w-full px-3 py-2 rounded-xl border border-surface-200 bg-white text-sm focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500"
                            >
                              <option value="乐观">乐观</option>
                              <option value="基准">基准</option>
                              <option value="悲观">悲观</option>
                            </select>
                          </div>
                          <label className="block text-sm">
                          预算年度
                          <input className="input-field w-full" inputMode="numeric" maxLength={4}
                            value={createForm.period} onChange={event => setCreateForm(form => ({ ...form, period: event.target.value }))} />
                        </label>
                        <div>
                            <label className="block text-sm text-surface-600 mb-1">假设条件 (JSON)</label>
                            <input
                              type="text"
                              value={createForm.assumptions}
                              onChange={e => setCreateForm(f => ({ ...f, assumptions: e.target.value }))}
                              placeholder='{"revenue_growth": 0.08}'
                              className="w-full px-3 py-2 rounded-xl border border-surface-200 bg-white text-sm font-mono focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500"
                            />
                          </div>
                        </div>
                        <div className="flex gap-3">
                          <button onClick={handleCreateScenario} className="btn-primary">
                            <CheckCircle2 size={14} /> 创建
                          </button>
                          <button onClick={() => setShowCreateForm(false)} className="btn-secondary">取消</button>
                        </div>
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>

                {/* Scenario list table */}
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-surface-200/60">
                        <th className="table-th-center">对比</th>
                        <th className="table-th">情景ID</th>
                        <th className="table-th">名称</th>
                        <th className="table-th-center">类型</th>
                        <th className="table-th">假设条件</th>
                        <th className="table-th">创建时间</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pagedScenarios.map(s => (
                        <tr key={s.id} className="border-b border-surface-100 hover:bg-finance-50/30 transition-colors">
                          <td className="py-3 px-3 text-center">
                            <input
                              type="checkbox"
                              checked={selectedForCompare.has(s.id)}
                              onChange={() => toggleCompareSelect(s.id)}
                              className="w-4 h-4 rounded border-surface-300 text-finance-600 focus:ring-finance-500"
                            />
                          </td>
                          <td className="py-3 px-3 font-mono text-xs text-finance-700">{s.id}</td>
                          <td className="py-3 px-3 text-surface-700 font-medium">{s.name}</td>
                          <td className="py-3 px-3 text-center">
                            <span className={TYPE_MAP[s.scenario_type]?.cls || 'badge-blue'}>
                              {TYPE_MAP[s.scenario_type]?.label || s.scenario_type}
                            </span>
                          </td>
                          <td className="py-3 px-3 text-xs text-surface-500 font-mono max-w-[200px] truncate">
                            {JSON.stringify(s.assumptions)}
                          </td>
                          <td className="py-3 px-3 text-xs text-surface-500">{s.created_at}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <Pagination currentPage={currentPage} totalPages={scenarioTotalPages} onPageChange={setCurrentPage} pageSize={pageSize} />
                </div>

                {/* Comparison results */}
                <AnimatePresence>
                  {comparisonData && (
                    <motion.div
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={{ opacity: 0, y: -8 }}
                      transition={{ duration: 0.2 }}
                      className="glass-card-static p-5 space-y-4"
                    >
                      <div className="flex items-center gap-2">
                        <GitCompare size={16} className="text-finance-600" />
                        <h3 className="text-sm font-semibold text-surface-700">情景对比结果</h3>
                      </div>
                      <p className="text-sm">{comparisonData.scenarios?.map((scenario: { name: string }) => scenario.name).join(' · ')}</p>
                      <p className="text-sm">{comparisonData.recommendation}</p>
                      {comparisonData.key_differences?.length ? (
                        <dl className="space-y-2">
                          {comparisonData.key_differences.map((item: { assumption: string; values: Record<string, unknown> }) => (
                            <div key={item.assumption} className="rounded border p-3">
                              <dt className="font-medium">{item.assumption}</dt>
                              {Object.entries(item.values).map(([label, value]) => (
                                <dd key={label} className="text-sm">{label} · {JSON.stringify(value)}</dd>
                              ))}
                            </div>
                          ))}
                        </dl>
                      ) : <p className="text-sm text-surface-500">已选情景使用相同假设</p>}
                    </motion.div>
                  )}
                </AnimatePresence>
              </motion.div>
            )}

            {/* ── Tab 2: 弹性调整 ── */}
            {activeTab === '弹性调整' && (
              <motion.div
                key="elastic"
                initial={{ opacity: 0, y: 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4 }}
                transition={{ duration: 0.15 }}
                className="space-y-5"
              >
                {/* Form */}
                <div className="glass-card-static p-5 space-y-4">
                  <div className="flex items-center gap-2 mb-2">
                    <SlidersHorizontal size={16} className="text-finance-600" />
                    <h3 className="text-sm font-semibold text-surface-700">弹性调整</h3>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                      <label className="block text-sm text-surface-600 mb-1">预算ID</label>
                      <input
                        type="text"
                        value={elasticForm.budget_id}
                        onChange={e => setElasticForm(f => ({ ...f, budget_id: e.target.value }))}
                        placeholder="输入预算ID"
                        className="w-full px-3 py-2 rounded-xl border border-surface-200 bg-white text-sm focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500"
                      />
                    </div>
                    <div>
                      <label className="block text-sm text-surface-600 mb-1">实际业务量</label>
                      <input
                        type="number"
                        value={elasticForm.actual_volume}
                        onChange={e => setElasticForm(f => ({ ...f, actual_volume: Number(e.target.value) }))}
                        placeholder="输入实际业务量"
                        className="w-full px-3 py-2 rounded-xl border border-surface-200 bg-white text-sm focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500"
                      />
                    </div>
                  </div>
                  <button onClick={handleElasticAdjust} className="btn-primary">
                    <SlidersHorizontal size={14} /> 执行调整
                  </button>
                </div>

                {/* Result */}
                <AnimatePresence>
                  {elasticResult && (
                    <motion.div
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={{ opacity: 0, y: -8 }}
                      transition={{ duration: 0.2 }}
                      className="space-y-4"
                    >
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <div className="glass-card p-5">
                          <p className="metric-label mb-2">基准金额</p>
                          <p className="metric-value">
                            <span className="bg-gradient-to-r from-finance-500 to-finance-700 bg-clip-text text-transparent">
                              ¥ {formatWan(elasticResult.base_amount)}
                            </span>
                          </p>
                        </div>
                        <div className="glass-card p-5">
                          <p className="metric-label mb-2">调整后金额</p>
                          <p className="metric-value">
                            <span className={clsx(
                              'bg-gradient-to-r bg-clip-text text-transparent',
                              elasticResult.capped ? 'from-alert-500 to-alert-600' : 'from-compliance-500 to-health-600'
                            )}>
                              ¥ {formatWan(elasticResult.adjusted_amount)}
                            </span>
                          </p>
                        </div>
                      </div>

                      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <div className="glass-card p-5">
                          <p className="metric-label mb-2">调整比例</p>
                          <p className={clsx('text-2xl font-bold font-display', Math.abs(elasticResult.adjustment_ratio) > 0.3 ? 'text-alert-600' : 'text-finance-600')}>
                            {(elasticResult.adjustment_ratio * 100).toFixed(1)}%
                          </p>
                        </div>
                        <div className={clsx(
                          'rounded-xl border-2 p-5 transition-all',
                          elasticResult.capped ? 'bg-alert-50/60 border-alert-300' : 'bg-compliance-50/60 border-compliance-300'
                        )}>
                          <p className="metric-label mb-2">封顶状态</p>
                          <div className="flex items-center gap-2">
                            {elasticResult.capped ? (
                              <>
                                <AlertTriangle size={20} className="text-alert-600" />
                                <span className="text-lg font-bold text-alert-600">已触发30%封顶</span>
                              </>
                            ) : (
                              <>
                                <CheckCircle2 size={20} className="text-compliance-600" />
                                <span className="text-lg font-bold text-compliance-600">未触发封顶</span>
                              </>
                            )}
                          </div>
                          <p className="text-xs text-surface-400 mt-1">
                            {elasticResult.capped ? '调整比例超过30%，已自动封顶' : '调整比例在30%以内，未触发封顶机制'}
                          </p>
                        </div>
                      </div>

                      {elasticResult.capped && (
                        <div className="p-4 rounded-xl border border-alert-200 bg-alert-50/50">
                          <div className="flex items-center gap-2 mb-2">
                            <ShieldAlert size={16} className="text-alert-600" />
                            <h3 className="text-sm font-semibold text-alert-800">封顶警告</h3>
                          </div>
                          <p className="text-sm text-surface-600">
                            弹性调整比例 {(elasticResult.adjustment_ratio * 100).toFixed(1)}% 已超过30%封顶线，系统已自动限制调整幅度。如需突破封顶，请提交特殊审批流程。
                          </p>
                        </div>
                      )}
                    </motion.div>
                  )}
                </AnimatePresence>
              </motion.div>
            )}

            {/* ── Tab 3: 压力测试 ── */}
            {activeTab === '压力测试' && (
              <motion.div
                key="stress"
                initial={{ opacity: 0, y: 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4 }}
                transition={{ duration: 0.15 }}
                className="space-y-5"
              >
                {/* Scenario selector */}
                <div className="toolbar">
                  <Zap size={14} className="text-finance-600" />
                  <span className="text-sm text-surface-500">选择情景</span>
                  <select
                    value={stressScenarioId}
                    onChange={e => setStressScenarioId(e.target.value)}
                    className="px-3 py-1.5 rounded-lg border border-surface-200 bg-white text-xs focus:outline-none focus:ring-2 focus:ring-finance-500/20 focus:border-finance-500"
                  >
                    <option value="">请选择</option>
                    {scenarios.map(s => (
                      <option key={s.id} value={s.id}>{s.name} ({TYPE_MAP[s.scenario_type]?.label || s.scenario_type})</option>
                    ))}
                  </select>
                  <button onClick={handleStressTest} className="btn-primary text-xs">
                    <Zap size={14} /> 执行压力测试
                  </button>
                </div>

                {/* Result */}
                <AnimatePresence>
                  {stressResult && (
                    <motion.div
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={{ opacity: 0, y: -8 }}
                      transition={{ duration: 0.2 }}
                      className="space-y-5"
                    >
                      {/* Base vs Stressed comparison */}
                      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                        {[
                          { label: '收入', base: stressResult.base.revenue, stressed: stressResult.stressed.revenue, change: stressResult.stressed.revenue - stressResult.base.revenue },
                          { label: '成本', base: stressResult.base.cost, stressed: stressResult.stressed.cost, change: stressResult.stressed.cost - stressResult.base.cost },
                          { label: '利润', base: stressResult.base.profit, stressed: stressResult.stressed.profit, change: stressResult.stressed.profit - stressResult.base.profit },
                        ].map(item => (
                          <div key={item.label} className="glass-card p-5">
                            <p className="metric-label mb-2">{item.label}</p>
                            <div className="space-y-1">
                              <div className="flex items-center justify-between">
                                <span className="text-xs text-surface-400">基准</span>
                                <span className="text-sm font-mono text-finance-600">¥ {formatWan(item.base)}</span>
                              </div>
                              <div className="flex items-center justify-between">
                                <span className="text-xs text-surface-400">压力</span>
                                <span className="text-sm font-mono text-alert-600">¥ {formatWan(item.stressed)}</span>
                              </div>
                              <div className="flex items-center justify-between pt-1 border-t border-surface-100">
                                <span className="text-xs text-surface-400">变动</span>
                                <span className={clsx('text-sm font-mono font-bold', item.change < 0 ? 'text-alert-600' : 'text-compliance-600')}>
                                  {item.change > 0 ? '+' : ''}¥ {formatWan(item.change)}
                                </span>
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>

                      {/* Chart */}
                      <div className="glass-card-static p-5">
                        <h3 className="text-sm font-semibold text-surface-700 mb-4">压力测试影响</h3>
                        <ReactECharts
                          option={{
                            tooltip: { trigger: 'axis' as const },
                            legend: { data: ['基准', '压力'], textStyle: { color: '#94a3b8', fontSize: 11 } },
                            grid: { left: 60, right: 20, bottom: 30, top: 40 },
                            xAxis: {
                              type: 'category' as const,
                              data: ['收入', '成本', '利润'],
                              axisLabel: { color: '#94a3b8', fontSize: 11 },
                              axisLine: { lineStyle: { color: '#e2e8f0' } },
                            },
                            yAxis: {
                              type: 'value' as const,
                              axisLabel: { color: '#94a3b8', fontSize: 10, formatter: (v: number) => formatWan(v) },
                              splitLine: { lineStyle: { color: '#f1f5f9' } },
                            },
                            series: [
                              {
                                name: '基准',
                                type: 'bar' as const,
                                data: [stressResult.base.revenue, stressResult.base.cost, stressResult.base.profit],
                                barWidth: 24,
                                itemStyle: { borderRadius: [4, 4, 0, 0], color: '#3b82f6' },
                              },
                              {
                                name: '压力',
                                type: 'bar' as const,
                                data: [stressResult.stressed.revenue, stressResult.stressed.cost, stressResult.stressed.profit],
                                barWidth: 24,
                                itemStyle: { borderRadius: [4, 4, 0, 0], color: '#ef4444' },
                              },
                            ],
                          }}
                          style={{ height: '260px' }}
                        />
                      </div>

                      {/* Recommendation */}
                      <div className="p-4 rounded-xl border border-finance-100 bg-finance-50/30">
                        <div className="flex items-center gap-2 mb-2">
                          <Info size={16} className="text-finance-600" />
                          <h3 className="text-sm font-semibold text-finance-800">建议</h3>
                        </div>
                        <p className="text-sm text-surface-600">{stressResult.recommendation || '暂无建议'}</p>
                      </div>

                      {/* v9.0 E.4：跨期影响链 */}
                      <div className="rounded-xl border-2 border-finance-200/60 bg-white p-5">
                        <div className="flex items-center justify-between mb-3">
                          <div>
                            <h3 className="text-sm font-semibold text-finance-800 flex items-center gap-2">
                              <Clock size={16} className="text-finance-600" />
                              跨期影响链
                            </h3>
                            <p className="text-[11px] text-surface-500 mt-0.5">
                              T+0 / T+3 / T+6 / T+12 月的传导路径与累计损失
                            </p>
                          </div>
                          <span className="text-[10px] text-surface-400 px-2 py-0.5 rounded bg-finance-50/60 border border-finance-200">
                            AI · 预测
                          </span>
                        </div>
                        <CrossPeriodImpactChart
                          data={null}
                          scenarioName={stressResult.scenario_name}
                          baseProfit={stressResult.base?.profit}
                          profitChangePct={stressResult.impact?.profit_change}
                        />
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </motion.div>
            )}

            {/* ── Tab 4: 紧急调拨 ── */}
            {activeTab === '紧急调拨' && (
              <div className="glass-card p-5">
                <Link to="/financial-workflows?kind=reserve" className="btn-primary">办理紧急储备拨付</Link>
              </div>
            )}
          </AnimatePresence>
        </div>
      </div>
    </div>
  );
}
