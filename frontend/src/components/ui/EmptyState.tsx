import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';
import { Inbox } from 'lucide-react';
import clsx from 'clsx';

export interface EmptyStateProps {
  title?: string;
  description?: ReactNode;
  icon?: LucideIcon;
  iconClassName?: string;
  action?: ReactNode;
  className?: string;
  compact?: boolean;
}

export default function EmptyState({
  title,
  description = '暂无数据',
  icon: Icon = Inbox,
  iconClassName,
  action,
  className,
  compact = false,
}: EmptyStateProps) {
  return (
    <div
      className={clsx(
        'empty-state',
        compact ? 'py-6' : 'py-10',
        className,
      )}
    >
      <div
        className={clsx(
          'mb-3 rounded-2xl bg-surface-50 border border-surface-200 text-surface-400 flex items-center justify-center',
          compact ? 'w-9 h-9' : 'w-11 h-11'
        )}
      >
        <Icon size={compact ? 16 : 20} className={iconClassName} />
      </div>
      {title ? (
        <p className={clsx('font-medium text-surface-700', compact ? 'text-sm' : 'text-sm')}>{title}</p>
      ) : null}
      <p className={clsx('empty-state-text max-w-md', title && 'mt-1')}>{description}</p>
      {action ? <div className="mt-3">{action}</div> : null}
    </div>
  );
}
