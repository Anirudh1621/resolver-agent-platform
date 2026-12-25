import type { ReactNode } from "react";
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Pie, PieChart, ResponsiveContainer, Scatter, ScatterChart, Tooltip,
  XAxis, YAxis, ZAxis,
} from "recharts";
import { compact } from "@/lib/format";

export const CHART_COLORS = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)", "var(--chart-4)", "var(--chart-5)"];
const axis = { stroke: "var(--fg-subtle)", fontSize: 11, tickLine: false, axisLine: false } as const;

export function ChartTooltip({ active, payload, label, format }:
  { active?: boolean; payload?: { name: string; value: number; color?: string; payload?: Record<string, unknown> }[]; label?: ReactNode;
    format?: (v: number, name: string) => string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-md border border-border-strong bg-surface px-2.5 py-2 text-[12px] shadow-pop">
      {label != null && <div className="mb-1 font-medium text-fg">{label}</div>}
      {payload.map((p) => (
        <div key={p.name} className="flex items-center gap-2 text-fg-muted">
          <span className="size-2 rounded-sm" style={{ background: p.color }} />
          <span className="flex-1">{p.name}</span>
          <span className="font-medium tabular-nums text-fg">{format ? format(p.value, p.name) : compact(p.value)}</span>
        </div>
      ))}
    </div>
  );
}

export function TrendChart({ data, series, height = 200, xFormat }:
  { data: object[]; series: { key: string; name: string; color: string }[]; height?: number;
    xFormat?: (v: string) => string }) {
  // With only a few time buckets a line just connects two points; bars show the same data honestly.
  if (data.length < 8) return <BarsChart data={data} series={series} height={height} xFormat={xFormat} />;
  return (
    <ResponsiveContainer width="100%" height={height}>
      <AreaChart data={data} margin={{ top: 6, right: 6, bottom: 0, left: -18 }}>
        <defs>
          {series.map((s) => (
            <linearGradient key={s.key} id={`grad-${s.key}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={s.color} stopOpacity={0.28} />
              <stop offset="100%" stopColor={s.color} stopOpacity={0} />
            </linearGradient>
          ))}
        </defs>
        <CartesianGrid stroke="var(--border)" vertical={false} />
        <XAxis dataKey="t" {...axis} tickFormatter={xFormat} minTickGap={24} />
        <YAxis {...axis} tickFormatter={(v) => compact(v)} allowDecimals={false} />
        <Tooltip content={<ChartTooltip />} labelFormatter={xFormat ? (l) => xFormat(String(l)) : undefined} cursor={{ stroke: "var(--border-strong)" }} />
        {series.map((s) => (
          <Area key={s.key} type="monotone" dataKey={s.key} name={s.name} stroke={s.color} strokeWidth={1.75}
            fill={`url(#grad-${s.key})`} dot={false} activeDot={{ r: 3 }} />
        ))}
      </AreaChart>
    </ResponsiveContainer>
  );
}

export function BarsChart({ data, series, height = 220, layout = "horizontal", xKey = "t", xFormat, stacked }:
  { data: object[]; series: { key: string; name: string; color: string }[]; height?: number;
    layout?: "horizontal" | "vertical"; xKey?: string; xFormat?: (v: string) => string; stacked?: boolean }) {
  const vertical = layout === "vertical";
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} layout={layout} margin={{ top: 4, right: 8, bottom: 0, left: vertical ? 4 : -18 }} barCategoryGap="22%">
        <CartesianGrid stroke="var(--border)" vertical={vertical} horizontal={!vertical} />
        {vertical ? (
          <>
            <XAxis type="number" {...axis} tickFormatter={(v) => compact(v)} allowDecimals={false} />
            <YAxis type="category" dataKey={xKey} {...axis} width={128} tickFormatter={xFormat} interval={0} />
          </>
        ) : (
          <>
            <XAxis dataKey={xKey} {...axis} tickFormatter={xFormat} minTickGap={16} />
            <YAxis {...axis} tickFormatter={(v) => compact(v)} allowDecimals={false} />
          </>
        )}
        <Tooltip content={<ChartTooltip />} labelFormatter={xFormat ? (l) => xFormat(String(l)) : undefined} cursor={{ fill: "var(--surface-2)" }} />
        {series.map((s, i) => (
          <Bar key={s.key} dataKey={s.key} name={s.name} fill={s.color} stackId={stacked ? "a" : undefined}
            radius={stacked && i < series.length - 1 ? 0 : vertical ? [0, 3, 3, 0] : [3, 3, 0, 0]} maxBarSize={vertical ? 14 : 28} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

export function Donut({ data, height = 180, center }:
  { data: { name: string; value: number; color: string }[]; height?: number; center?: ReactNode }) {
  const total = data.reduce((a, d) => a + d.value, 0);
  return (
    <div className="relative" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <PieChart>
          <Pie data={total ? data : [{ name: "none", value: 1, color: "var(--surface-3)" }]} dataKey="value" nameKey="name"
            innerRadius="68%" outerRadius="94%" paddingAngle={total ? 2 : 0} stroke="none" isAnimationActive={false}>
            {(total ? data : [{ color: "var(--surface-3)" }]).map((d, i) => <Cell key={i} fill={d.color} />)}
          </Pie>
          {total > 0 && <Tooltip content={<ChartTooltip />} />}
        </PieChart>
      </ResponsiveContainer>
      {center && <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">{center}</div>}
    </div>
  );
}

export function LatencyScatter({ data, height = 220 }: { data: { i: number; latency_ms: number; tokens: number; ok: boolean }[]; height?: number }) {
  return (
    <ResponsiveContainer width="100%" height={height}>
      <ScatterChart margin={{ top: 6, right: 8, bottom: 0, left: -10 }}>
        <CartesianGrid stroke="var(--border)" />
        <XAxis type="number" dataKey="i" name="Call" {...axis} allowDecimals={false} />
        <YAxis type="number" dataKey="latency_ms" name="Latency" unit=" ms" {...axis} tickFormatter={(v) => compact(v)} />
        <ZAxis type="number" dataKey="tokens" range={[18, 120]} name="Tokens" />
        <Tooltip content={<ChartTooltip format={(v, n) => (n === "Latency" ? `${Math.round(v)} ms` : compact(v))} />}
          cursor={{ strokeDasharray: "3 3", stroke: "var(--border-strong)" }} />
        <Scatter data={data.filter((d) => d.ok)} name="Succeeded" fill="var(--chart-1)" fillOpacity={0.65} />
        <Scatter data={data.filter((d) => !d.ok)} name="Failed" fill="var(--danger)" />
      </ScatterChart>
    </ResponsiveContainer>
  );
}

export function Legend({ items }: { items: { label: string; color: string; value?: ReactNode }[] }) {
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1.5">
      {items.map((it) => (
        <span key={it.label} className="flex items-center gap-1.5 text-[12px] text-fg-muted">
          <span className="size-2 rounded-sm" style={{ background: it.color }} />
          {it.label}
          {it.value != null && <span className="font-medium tabular-nums text-fg">{it.value}</span>}
        </span>
      ))}
    </div>
  );
}
