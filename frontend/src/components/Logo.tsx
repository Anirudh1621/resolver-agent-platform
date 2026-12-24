import { cn } from "@/lib/utils";

/** The Resolver mark: an "R" whose leg closes the loop, with a node for the agent. */
export function LogoMark({ size = 24, className }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="none" className={cn("shrink-0", className)} aria-hidden>
      <rect width="32" height="32" rx="8" fill="var(--accent)" />
      <path d="M10 23V9h6.2a4.3 4.3 0 0 1 0 8.6H10" stroke="var(--accent-fg)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M15.4 17.6 21 23" stroke="var(--accent-fg)" strokeWidth="2.6" strokeLinecap="round" />
      <circle cx="23" cy="9.6" r="2.1" fill="var(--accent-fg)" opacity="0.7" />
    </svg>
  );
}

export function Logo({ collapsed, className }: { collapsed?: boolean; className?: string }) {
  return (
    <div className={cn("flex items-center gap-2.5", className)}>
      <LogoMark size={26} />
      {!collapsed && <span className="text-[15px] font-semibold tracking-[-0.02em] text-fg">Resolver</span>}
    </div>
  );
}
