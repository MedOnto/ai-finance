import type { ReactNode } from 'react';
import { AlertCircle, CheckCircle2, Info, AlertTriangle } from 'lucide-react';
import clsx from 'clsx';

export type InlineAlertTone = 'error' | 'warning' | 'success' | 'info';

export interface InlineAlertProps {
  tone?: InlineAlertTone;
  children: ReactNode;
  className?: string;
  action?: ReactNode;
}

const TONE = {
  error: {
    wrap: 'bg-alert-50 border-alert-200 text-alert-800',
    icon: AlertCircle,
  },
  warning: {
    wrap: 'bg-warning-50 border-warning-200 text-warning-800',
    icon: AlertTriangle,
  },
  success: {
    wrap: 'bg-compliance-50 border-compliance-200 text-compliance-800',
    icon: CheckCircle2,
  },
  info: {
    wrap: 'bg-brand-50 border-brand-200 text-brand-800',
    icon: Info,
  },
} as const;

export default function InlineAlert({
  tone = 'error',
  children,
  className,
  action,
}: InlineAlertProps) {
  const cfg = TONE[tone];
  const Icon = cfg.icon;
  return (
    <div
      role="alert"
      className={clsx(
        'flex items-start gap-2 rounded-xl border px-3 py-2.5 text-sm',
        cfg.wrap,
        className,
      )}
    >
      <Icon size={16} className="mt-0.5 shrink-0 opacity-80" />
      <div className="flex-1 min-w-0">{children}</div>
      {action ? <div className="shrink-0">{action}</div> : null}
    </div>
  );
}
