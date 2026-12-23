const TOOL_STYLES: Record<string, string> = {
  codex: "bg-emerald-50 text-emerald-700 border-emerald-200",
  opencode: "bg-sky-50 text-sky-700 border-sky-200",
  zcode: "bg-indigo-50 text-indigo-700 border-indigo-200",
  dsh: "bg-violet-50 text-violet-700 border-violet-200",
  pi: "bg-amber-50 text-amber-800 border-amber-200",
  agy: "bg-rose-50 text-rose-700 border-rose-200",
  orca: "bg-cyan-50 text-cyan-800 border-cyan-200",
  claude: "bg-orange-50 text-orange-700 border-orange-200",
};

export function SourceBadge({ tag, compact = false }: { tag: string; compact?: boolean }) {
  const baseTool = tag.split(":")[0].toLowerCase();
  const cls = TOOL_STYLES[baseTool] || "bg-slate-100 text-slate-700 border-slate-200";
  return (
    <span
      className={`inline-flex items-center rounded-md border font-medium ${cls} ${
        compact ? "px-1.5 py-0.5 text-[11px]" : "px-2 py-0.5 text-xs"
      }`}
    >
      {tag}
    </span>
  );
}
