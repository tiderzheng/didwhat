import { useEffect, useRef, useState } from "react";
import { compactNumber, tokenNumber, type ModelUsage, type UsageGroup } from "../usageApi";

const colors = ["#3b82f6", "#14b8a6", "#8b5cf6", "#f59e0b", "#ec4899", "#64748b"];

export function UsageTrend({ data, metric }: { data: ModelUsage; metric: "tokens" | "records" }) {
  const [hover, setHover] = useState<number | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const [canvasWidth, setCanvasWidth] = useState(760);
  useEffect(() => {
    if (!container.current) return;
    const observer = new ResizeObserver(entries => setCanvasWidth(Math.max(260, Math.round(entries[0].contentRect.width))));
    observer.observe(container.current);
    return () => observer.disconnect();
  }, []);
  const series = data.series;
  const maximum = Math.max(1, ...series.map(row => metric === "tokens" ? row.total_tokens || 0 : row.record_count));
  const unit = 10 ** Math.floor(Math.log10(maximum));
  const ceiling = Math.ceil(maximum / unit) * unit;
  const left = 64, top = 18, width = canvasWidth - 84, height = 210;
  const step = width / Math.max(1, series.length), bar = Math.min(42, step * .7);
  const labelCount = Math.min(series.length, 8, Math.max(2, Math.floor(width / 65)));
  const labels = new Set(Array.from({ length: labelCount }, (_, index) => Math.round(index * (series.length - 1) / Math.max(1, labelCount - 1))));
  const current = hover === null ? null : series[hover];
  return <div className="relative" ref={container}>
    <svg viewBox={`0 0 ${canvasWidth} 275`} className="w-full" role="img" aria-label={metric === "tokens" ? "Token 用量趋势" : "模型用量记录趋势"}>
      {[0, 1, 2, 3].map(index => {
        const y = top + height * index / 3;
        return <g key={index}><line x1={left} x2={canvasWidth - 20} y1={y} y2={y} stroke="#e2e8f0" strokeDasharray="3 4" />
          <text x={left - 12} y={y + 5} textAnchor="end" fill="#64748b" fontSize="13">{compactNumber(ceiling * (1 - index / 3))}</text></g>;
      })}
      {series.map((row, index) => {
        const x = left + step * (index + .5) - bar / 2;
        const tokens = row.token_parts;
        const parts = metric === "records" ? [[row.record_count, colors[0]]] : [
          [Math.max(0, tokens.input_tokens - tokens.cache_read_tokens), colors[0]],
          [tokens.cache_read_tokens, colors[2]], [tokens.output_tokens, colors[1]], [tokens.other_tokens, colors[5]],
        ];
        let y = top + height;
        return <g key={row.date} onMouseEnter={() => setHover(index)} onMouseLeave={() => setHover(null)}>
          {parts.map(([value, color], part) => {
            const h = Number(value) / ceiling * height;
            y -= h;
            return <rect key={part} x={x} y={y} width={bar} height={h} fill={String(color)} rx="2" opacity={hover === null || hover === index ? 1 : .5} />;
          })}
          <rect x={x - 4} y={top} width={bar + 8} height={height} fill="transparent" tabIndex={0}
            onFocus={() => setHover(index)} onBlur={() => setHover(null)}
            aria-label={`${row.date}，${tokenNumber(row.total_tokens)} Token，${row.record_count} 条记录`}>
            <title>{row.date} · {tokenNumber(row.total_tokens)} Token · {row.record_count} 条记录</title>
          </rect>
          {labels.has(index) &&
            <text x={x + bar / 2} y={255} textAnchor="middle" fill="#64748b" fontSize="13">{data.granularity === "month" ? row.date : row.date.slice(5)}</text>}
        </g>;
      })}
    </svg>
    {current && <div className="pointer-events-none absolute left-1/2 top-1 z-10 -translate-x-1/2 rounded-xl bg-slate-900 px-4 py-2 text-sm text-white shadow-lg" role="status">
      <b>{current.date}</b> · {tokenNumber(current.total_tokens)} Token · {current.record_count} 条记录
    </div>}
    {(!series.length || !data.summary.record_count || metric === "tokens" && !data.summary.usage_covered_records) &&
      <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-sm text-slate-500">{data.summary.record_count ? "当前记录未提供总 Token" : "暂无按日用量记录"}</div>}
  </div>;
}

export function UsageSources({ rows, selected, onSelect }: { rows: UsageGroup[]; selected: string; onSelect?: (source: string) => void }) {
  const total = rows.reduce((sum, row) => sum + row.record_count, 0);
  let offset = 0;
  return <div>
    <div className="relative mx-auto h-36 w-36">
      <svg viewBox="0 0 140 140" className="h-full w-full -rotate-90" role="img" aria-label="各工具用量记录占比">
        <circle cx="70" cy="70" r="56" fill="none" stroke="#f1f5f9" strokeWidth="14" />
        {rows.map((row, index) => {
          const length = total ? row.record_count / total * 351.86 : 0;
          const start = offset; offset += length;
          return <circle key={row.source} cx="70" cy="70" r="56" fill="none" stroke={colors[index % colors.length]} strokeWidth="14"
            strokeDasharray={`${length} 351.86`} strokeDashoffset={-start}><title>{row.source} · {row.record_count} 条记录</title></circle>;
        })}
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center"><b className="text-2xl tabular-nums">{compactNumber(total)}</b><span className="text-xs text-slate-500">用量记录</span></div>
    </div>
    <div className="mt-4 space-y-1">
      {rows.map((row, index) => <button key={row.source} disabled={!onSelect} onClick={() => onSelect?.(selected === row.source ? "" : row.source || "")}
        className={`flex w-full items-center justify-between gap-3 rounded-lg px-2 py-2 text-sm hover:bg-slate-50 ${selected === row.source ? "bg-blue-50" : ""}`}>
        <span className="flex min-w-0 items-center gap-2"><i className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: colors[index % colors.length] }} /><span className="truncate">{row.source}</span></span>
        <span className="shrink-0 tabular-nums text-slate-500">{total ? Math.round(row.record_count / total * 100) : 0}%</span>
      </button>)}
      {!rows.length && <p className="py-3 text-center text-sm text-slate-500">当前范围没有记录</p>}
    </div>
  </div>;
}
