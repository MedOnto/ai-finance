import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';
import clsx from 'clsx';

export interface PageHeaderProps {
  title: ReactNode;
  description?: ReactNode;
  icon?: LucideIcon;
  actions?: ReactNode;
  className?: string;
  /** 驾驶舱等场景可用稍小标题 */
  size?: 'default' | 'compact';
}

export default function PageHeader({
  title,
  description,
  icon: Icon,
  actions,
  className,
  size = 'default',
}: PageHeaderProps) {
  return (
    <div className={clsx('flex items-start justify-between gap-4 flex-wrap', className)}>
      <div className="min-w-0">
        <h1
          className={clsx(
            'font-bold text-finance-800 font-display tracking-tight flex items-center gap-2',
            size === 'compact' ? 'text-xl' : 'text-2xl'
          )}
        >
          {Icon ? <Icon size={size === 'compact' ? 20 : 22} className="text-finance-600 shrink-0" /> : null}
          {title}
        </h1>
        {description ? (
          typeof description === 'string' ? (
            <p className={clsx('page-desc', size === 'compact' && 'text-xs')}>{description}</p>
          ) : (
            <div className={clsx('page-desc space-y-1', size === 'compact' && 'text-xs')}>{description}</div>
          )
        ) : null}
      </div>
      {actions ? <div className="flex items-center gap-2 flex-wrap shrink-0">{actions}</div> : null}
    </div>
  );
}
