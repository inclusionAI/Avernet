import React from 'react';
import { Button, type ButtonProps } from './Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from './Tooltip';

interface IconButtonProps extends Omit<ButtonProps, 'size' | 'children'> {
  label: string;
  /** 可访问名称覆盖；缺省用 label（视觉 Tooltip 与读屏名称可分离）。 */
  ariaLabel?: string;
  disabledReason?: string;
  icon: React.ReactNode;
  size?: 'sm' | 'md';
}

/** 图标按钮统一提供可访问名称和 Tooltip，避免依赖浏览器 title 提示。 */
export const IconButton = React.forwardRef<HTMLButtonElement, IconButtonProps>(
  ({ label, ariaLabel, disabledReason, icon, size = 'md', className, ...props }, ref) => {
    const tooltipReason = props.disabled ? disabledReason : undefined;
    const buttonClassName = size === 'sm' ? `h-7 w-7 ${className ?? ''}` : className;
    const button = (
      <Button
        ref={ref}
        aria-label={ariaLabel ?? label}
        size="icon"
        variant="ghost"
        className={tooltipReason ? `pointer-events-none ${buttonClassName ?? ''}` : buttonClassName}
        {...props}
      >
        {icon}
      </Button>
    );
    return (
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            {tooltipReason ? <span tabIndex={0} className="inline-flex cursor-not-allowed">{button}</span> : button}
          </TooltipTrigger>
          <TooltipContent>{tooltipReason ?? label}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    );
  },
);
IconButton.displayName = 'IconButton';
