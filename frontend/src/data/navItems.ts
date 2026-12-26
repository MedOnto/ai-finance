import {
  LayoutDashboard, Bot, Wallet, Receipt, CheckSquare, AlertTriangle, BarChart3, RotateCcw,
  FileText, Network, Settings, Target, FileSignature, Droplets, Layers, ShieldCheck,
  FlaskConical, Users, GitBranch, Brain, Inbox, ClipboardList, type LucideIcon,
} from 'lucide-react';

export interface NavItem {
  id: string;
  label: string;
  icon: LucideIcon;
  path: string;
  badgeKey?: string;
  roles?: readonly string[];
}

const group = ['admin', 'cfo'] as const;
const finance = ['admin', 'cfo', 'finance_bp', 'center_manager'] as const;

export const navSections: { title: string; items: NavItem[] }[] = [
  {
    title: '工作台',
    items: [
      { id: 'dashboard', label: '驾驶舱', icon: LayoutDashboard, path: '/dashboard' },
      { id: 'inbox', label: '我的待办', icon: Inbox, path: '/inbox' },
      { id: 'ai-agent', label: 'AI 助手', icon: Bot, path: '/ai-agent' },
    ],
  },
  {
    title: '预算与核销',
    items: [
      { id: 'budget', label: '预算管理', icon: Wallet, path: '/budget' },
      { id: 'expense', label: '费用报销', icon: Receipt, path: '/expense', badgeKey: 'pending_expenses' },
      { id: 'approval', label: '审批工作台', icon: CheckSquare, path: '/approval', badgeKey: 'pending_approvals' },
      { id: 'alert', label: '预警中心', icon: AlertTriangle, path: '/alert', badgeKey: 'active_alerts' },
      { id: 'contracts', label: '合同台账', icon: FileSignature, path: '/contracts' },
      { id: 'forms', label: '表单中心', icon: ClipboardList, path: '/forms' },
      { id: 'financial-workflows', label: '财务会签与试算', icon: FileSignature, path: '/financial-workflows', roles: finance },
    ],
  },
  {
    title: '经营管理',
    items: [
      { id: 'analysis', label: '经营分析', icon: BarChart3, path: '/analysis' },
      { id: 'business-review', label: '经营分析会', icon: Users, path: '/business-review', roles: finance },
      { id: 'report', label: '报表中心', icon: FileText, path: '/report', roles: group },
      { id: 'strategic', label: '战略意图', icon: Target, path: '/strategic', roles: group },
      { id: 'cashflow', label: '现金流监控', icon: Droplets, path: '/cashflow', roles: group },
      { id: 'scenario', label: '情景规划', icon: Layers, path: '/scenario', roles: group },
      { id: 'pipeline', label: '研发管线', icon: FlaskConical, path: '/pipeline', roles: group },
      { id: 'pdca', label: 'PDCA 复盘', icon: RotateCcw, path: '/pdca', roles: group },
      { id: 'hcp', label: 'HCP 合规', icon: ShieldCheck, path: '/hcp', roles: group },
    ],
  },
  {
    title: '系统管理',
    items: [
      { id: 'ontology', label: '本体管理', icon: Network, path: '/ontology', roles: group },
      { id: 'impact', label: '影响力评估', icon: GitBranch, path: '/impact', roles: group },
      { id: 'auditor', label: '推理审计员', icon: Brain, path: '/auditor', roles: group },
      { id: 'eval', label: 'AI 评估与运行指标', icon: FlaskConical, path: '/eval', roles: group },
      { id: 'settings', label: '系统设置', icon: Settings, path: '/settings', roles: group },
    ],
  },
];

export function navigationForRole(role: string) {
  return navSections.map(section => ({
    ...section,
    items: section.items.filter(item => !item.roles || item.roles.includes(role)),
  })).filter(section => section.items.length > 0);
}
