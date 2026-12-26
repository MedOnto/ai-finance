import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import { LogIn, Eye, EyeOff } from 'lucide-react';
import { authApi } from '../services/api';
import { useAppStore } from '../store';
import InlineAlert from '../components/ui/InlineAlert';

export default function LoginPage() {
  const navigate = useNavigate();
  const { login } = useAppStore();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [touched, setTouched] = useState({ username: false, password: false });

  const usernameError = touched.username && !username.trim() ? '请输入用户名' : '';
  const passwordError = touched.password && !password.trim() ? '请输入密码' : '';
  const canSubmit = username.trim() && password.trim() && !loading;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setTouched({ username: true, password: true });
    if (!canSubmit) return;

    setLoading(true);
    setError('');
    try {
      const response = await authApi.login(username, password);
      const accessToken = (response as any).access_token;
      localStorage.setItem('auth_token', accessToken);
      const meResponse = await authApi.getMe();
      const user = (meResponse as any).data || meResponse;
      login(accessToken, user);
      navigate('/dashboard', { replace: true });
    } catch (err: any) {
      setError(err.message || '登录失败，请检查用户名和密码');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-surface-50 relative overflow-hidden">
      <div className="absolute inset-0 overflow-hidden pointer-events-none">
        <div className="absolute -top-40 -right-40 w-[28rem] h-[28rem] rounded-full bg-brand-200/25 blur-3xl" />
        <div className="absolute -bottom-40 -left-40 w-[28rem] h-[28rem] rounded-full bg-finance-200/25 blur-3xl" />
        <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top,_rgba(255,255,255,0.9),_transparent_55%)]" />
      </div>

      <motion.div
        initial={{ opacity: 0, y: 16 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.35 }}
        className="relative w-full max-w-md mx-4"
      >
        <div className="glass-card p-8">
          <div className="text-center mb-8">
            <div className="w-14 h-14 rounded-2xl bg-gradient-to-br from-brand-500 to-finance-700 flex items-center justify-center mx-auto mb-4 shadow-md shadow-brand-500/25">
              <span className="text-white font-bold text-xl">F</span>
            </div>
            <h1 className="text-2xl font-bold text-finance-800 font-display tracking-tight">AI-Finance</h1>
            <p className="page-desc">财务管理 AI 原生系统</p>
          </div>

          <form onSubmit={handleSubmit} className="space-y-5">
            {error ? (
              <motion.div initial={{ opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }}>
                <InlineAlert>{error}</InlineAlert>
              </motion.div>
            ) : null}

            <div>
              <label className="form-label" htmlFor="login-username">用户名</label>
              <input
                id="login-username"
                type="text"
                value={username}
                onChange={e => setUsername(e.target.value)}
                onBlur={() => setTouched(t => ({ ...t, username: true }))}
                placeholder="请输入用户名"
                autoComplete="username"
                className="input-field w-full py-2.5"
              />
              {usernameError ? <p className="text-xs text-alert-600 mt-1">{usernameError}</p> : null}
            </div>

            <div>
              <label className="form-label" htmlFor="login-password">密码</label>
              <div className="relative">
                <input
                  id="login-password"
                  type={showPassword ? 'text' : 'password'}
                  value={password}
                  onChange={e => setPassword(e.target.value)}
                  onBlur={() => setTouched(t => ({ ...t, password: true }))}
                  placeholder="请输入密码"
                  autoComplete="current-password"
                  className="input-field w-full py-2.5 pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword(!showPassword)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-surface-400 hover:text-surface-600 transition-colors"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
              {passwordError ? <p className="text-xs text-alert-600 mt-1">{passwordError}</p> : null}
            </div>

            <button
              type="submit"
              disabled={!canSubmit}
              className="btn-primary w-full py-2.5 rounded-xl shadow-md shadow-brand-500/20 bg-gradient-to-r from-brand-500 to-finance-600 hover:from-brand-600 hover:to-finance-700 border-0"
            >
              {loading ? (
                <span className="inline-block w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
              ) : (
                <LogIn size={16} />
              )}
              {loading ? '登录中...' : '登录'}
            </button>
          </form>
        </div>
      </motion.div>
    </div>
  );
}
