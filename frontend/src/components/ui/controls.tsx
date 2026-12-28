import * as SelectPrimitive from "@radix-ui/react-select";
import * as SwitchPrimitive from "@radix-ui/react-switch";
import * as TabsPrimitive from "@radix-ui/react-tabs";
import { Check, ChevronDown } from "lucide-react";
import type { ComponentPropsWithoutRef, ReactNode } from "react";
import { cn } from "@/lib/utils";

// ------------------------------------------------------------------ tabs

export const Tabs = TabsPrimitive.Root;
export const TabsContent = TabsPrimitive.Content;

export function TabsList({ className, ...props }: ComponentPropsWithoutRef<typeof TabsPrimitive.List>) {
  return <TabsPrimitive.List className={cn("flex items-center gap-0.5 overflow-x-auto", className)} {...props} />;
}

export function TabsTrigger({ className, children, count, ...props }:
  ComponentPropsWithoutRef<typeof TabsPrimitive.Trigger> & { count?: number }) {
  return (
    <TabsPrimitive.Trigger
      className={cn("relative inline-flex h-9 shrink-0 items-center gap-1.5 px-2.5 text-[13px] font-medium text-fg-subtle outline-none transition-colors",
        "hover:text-fg data-[state=active]:text-fg [&_svg]:size-[14px]",
        "after:absolute after:inset-x-2 after:-bottom-px after:h-[2px] after:rounded-full after:bg-transparent data-[state=active]:after:bg-accent",
        "focus-visible:ring-2 focus-visible:ring-ring rounded-sm", className)}
      {...props}
    >
      {children}
      {count != null && count > 0 && (
        <span className="rounded bg-surface-3 px-1 text-[10.5px] tabular-nums text-fg-muted">{count}</span>
      )}
    </TabsPrimitive.Trigger>
  );
}

/** Pill-style segmented control (filters, view toggles). */
export function Segmented<T extends string>({ value, onChange, options, className }:
  { value: T; onChange: (v: T) => void; options: { value: T; label: ReactNode }[]; className?: string }) {
  return (
    <div role="tablist" className={cn("inline-flex rounded-md border border-border bg-surface-2 p-0.5", className)}>
      {options.map((o) => (
        <button key={o.value} role="tab" aria-selected={value === o.value} onClick={() => onChange(o.value)}
          className={cn("h-6 whitespace-nowrap rounded-[5px] px-2.5 text-[12px] font-medium transition-colors",
            value === o.value ? "bg-surface text-fg shadow-soft" : "text-fg-subtle hover:text-fg")}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ select

export function Select({ value, onValueChange, options, placeholder, className, size = "md", ariaLabel }:
  { value: string; onValueChange: (v: string) => void; options: { value: string; label: ReactNode }[]; placeholder?: string;
    className?: string; size?: "sm" | "md"; ariaLabel?: string }) {
  return (
    <SelectPrimitive.Root value={value} onValueChange={onValueChange}>
      <SelectPrimitive.Trigger aria-label={ariaLabel}
        className={cn("inline-flex items-center justify-between gap-2 rounded-md border border-border bg-surface px-2.5 text-[13px] text-fg shadow-soft",
          "hover:border-border-strong focus:outline-none focus:ring-[3px] focus:ring-accent/15 data-[placeholder]:text-fg-subtle",
          size === "sm" ? "h-7 text-[12.5px]" : "h-8", className)}>
        <SelectPrimitive.Value placeholder={placeholder} />
        <SelectPrimitive.Icon><ChevronDown className="size-3.5 text-fg-subtle" /></SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectPrimitive.Portal>
        <SelectPrimitive.Content position="popper" sideOffset={4}
          className="z-[60] max-h-[320px] min-w-[var(--radix-select-trigger-width)] overflow-hidden rounded-lg border border-border bg-surface p-1 shadow-pop animate-pop-in">
          <SelectPrimitive.Viewport>
            {options.map((o) => (
              <SelectPrimitive.Item key={o.value} value={o.value}
                className="relative flex cursor-default select-none items-center rounded-md py-1.5 pl-7 pr-2 text-[13px] outline-none data-[highlighted]:bg-surface-2">
                <SelectPrimitive.ItemIndicator className="absolute left-2"><Check className="size-3.5 text-accent" /></SelectPrimitive.ItemIndicator>
                <SelectPrimitive.ItemText>{o.label}</SelectPrimitive.ItemText>
              </SelectPrimitive.Item>
            ))}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}

// ------------------------------------------------------------------ switch

export function Switch({ className, ...props }: ComponentPropsWithoutRef<typeof SwitchPrimitive.Root>) {
  return (
    <SwitchPrimitive.Root
      className={cn("inline-flex h-[18px] w-8 shrink-0 items-center rounded-full border border-transparent bg-surface-3 transition-colors",
        "data-[state=checked]:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50", className)}
      {...props}
    >
      <SwitchPrimitive.Thumb className="block size-[14px] translate-x-[2px] rounded-full bg-white shadow transition-transform data-[state=checked]:translate-x-[15px]" />
    </SwitchPrimitive.Root>
  );
}
