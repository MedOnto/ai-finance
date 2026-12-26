import { BrowserRouter, Routes, Route, Navigate, Link } from 'react-router-dom';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import Layout from './components/Layout';
import DashboardPage from './pages/DashboardPage';
import BudgetPage from './pages/BudgetPage';
import ExpensePage from './pages/ExpensePage';
import ApprovalPage from './pages/ApprovalPage';
import AlertPage from './pages/AlertPage';
import AnalysisPage from './pages/AnalysisPage';
import PdcaPage from './pages/PdcaPage';
import ReportPage from './pages/ReportPage';
import OntologyPage from './pages/OntologyPage';
import SettingsPage from './pages/SettingsPage';
import EvalPage from './pages/EvalPage';
import ChatPage from './pages/ChatPage';
import StrategicPage from './pages/StrategicPage';
import FormCenterPage from './pages/FormCenterPage';
import ContractPage from './pages/ContractPage';
import CashFlowPage from './pages/CashFlowPage';
import ScenarioPage from './pages/ScenarioPage';
import HcpCompliancePage from './pages/HcpCompliancePage';
import PipelinePage from './pages/PipelinePage';
import BusinessReviewPage from './pages/BusinessReviewPage';
import ImpactAssessmentPage from './pages/ImpactAssessmentPage';
import ReasoningAuditorPage from './pages/ReasoningAuditorPage';
import LoginPage from './pages/LoginPage';
import FinancialWorkflowPage from './pages/FinancialWorkflowPage';
import TrialWorkspace from './pages/TrialWorkspace';
import TrialAnalysisPage from './pages/TrialAnalysisPage';
import InboxPage from './pages/InboxPage';
import { trialApi } from './services/api';
import ToastContainer from './components/ToastContainer';
import { CommandPalette } from './components/ai';
import { useAppStore } from './store';
import type { ReactNode } from 'react';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30000,
      retry: 1,
    },
  },
});

function ProtectedRoute({ children }: { children: ReactNode }) {
  const isAuthenticated = useAppStore((s) => s.isAuthenticated);
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

function SettingsRoute({ children }: { children: ReactNode }) {
  const user = useAppStore((s) => s.user);
  if (user?.role !== 'admin' && user?.role !== 'cfo') {
    return <Navigate to="/dashboard" replace />;
  }
  return <>{children}</>;
}

function AnalysisRoute() {
  const role = useAppStore(state => state.user?.role);
  return role === 'admin' || role === 'cfo' ? <AnalysisPage /> : <TrialAnalysisPage trial={false} />;
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ApplicationRoutes />
        <ToastContainer />
      </BrowserRouter>
    </QueryClientProvider>
  );
}

function ApplicationRoutes() {
  const mode = useQuery({ queryKey: ['trial-mode'], queryFn: trialApi.mode, staleTime: Infinity });
  if (mode.isPending) {
    return <div className="p-8 text-sm text-surface-600" role="status">正在连接财务系统…</div>;
  }
  if (mode.isError) {
    return (
      <div className="p-8 text-sm text-surface-600" role="alert">
        无法连接财务系统。 <button className="btn-secondary" onClick={() => mode.refetch()}>重试</button>
      </div>
    );
  }
  if (mode.data.trial) {
    const features = mode.data.features || [];
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        {['/dashboard', '/alert', '/budget'].map(path =>
          <Route key={path} path={path} element={<ProtectedRoute><TrialWorkspace features={features} /></ProtectedRoute>} />
        )}
        {features.includes('ai_read') && <Route path="/ai-agent" element={
          <ProtectedRoute><main className="p-5">
            <Link to="/dashboard" className="mb-3 inline-block text-sm text-finance-700 underline">返回本周拍板</Link>
            <ChatPage />
          </main></ProtectedRoute>
        } />}
        {features.includes('analysis_read') && <Route path="/analysis" element={<ProtectedRoute><TrialAnalysisPage /></ProtectedRoute>} />}
        <Route path="*" element={<Navigate to="/dashboard" replace />} />
      </Routes>
    );
  }
  return (
    <>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route element={<ProtectedRoute><Layout /></ProtectedRoute>}>
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/ai-agent" element={<ChatPage />} />
            <Route path="/inbox" element={<InboxPage />} />
            <Route path="/budget" element={<BudgetPage />} />
            <Route path="/expense" element={<ExpensePage />} />
            <Route path="/approval" element={<ApprovalPage />} />
            <Route path="/alert" element={<AlertPage />} />
            <Route path="/analysis" element={<AnalysisRoute />} />
            <Route path="/pdca" element={<PdcaPage />} />
            <Route path="/report" element={<ReportPage />} />
            <Route path="/ontology" element={<OntologyPage />} />
            <Route path="/financial-workflows" element={<FinancialWorkflowPage />} />
            <Route path="/strategic" element={<StrategicPage />} />
            <Route path="/forms" element={<FormCenterPage />} />
            <Route path="/contracts" element={<ContractPage />} />
            <Route path="/cashflow" element={<CashFlowPage />} />
            <Route path="/scenario" element={<ScenarioPage />} />
            <Route path="/hcp" element={<HcpCompliancePage />} />
            <Route path="/pipeline" element={<PipelinePage />} />
            <Route path="/business-review" element={<BusinessReviewPage />} />
            <Route path="/impact" element={<ImpactAssessmentPage />} />
            <Route path="/auditor" element={<ReasoningAuditorPage />} />
            <Route path="/eval" element={<SettingsRoute><EvalPage /></SettingsRoute>} />
            <Route path="/settings" element={<SettingsRoute><SettingsPage /></SettingsRoute>} />
            <Route path="/" element={<Navigate to="/dashboard" replace />} />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Route>
        </Routes>
        <CommandPalette />
    </>
  );
}
