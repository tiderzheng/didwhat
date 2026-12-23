import { useState } from "react";
import { createBacklogItem } from "../reportApi";

type Props = { open: boolean; onClose: () => void; load: () => Promise<void>;
  setError: (value: string | null) => void; setNotice: (value: string | null) => void };

export function BacklogAddForm({ open, onClose, load, setError, setNotice }: Props) {
  const [newProject, setNewProject] = useState("");
  const [newText, setNewText] = useState("");
  const [newStatus, setNewStatus] = useState("completed");
  const [newPlannedDate, setNewPlannedDate] = useState("");


  const handleAddItem = async () => {
    if (!newProject.trim() || !newText.trim()) {
      setError("请填写项目名称和任务内容。");
      return;
    }
    setError(null);
    try {
      await createBacklogItem({
        project_name: newProject.trim(),
        text: newText.trim(),
        work_status: newStatus,
        planned_date: newPlannedDate || undefined,
      });
      setNewText("");
      setNewPlannedDate("");
      onClose();
      setNotice("已添加到日报素材库。");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "添加失败");
    }
  };

  if (!open) return null;
  return (
        <section className="rounded-xl border border-gray-200 bg-white p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-gray-900">手动添加素材到暂存池</h3>
            <button onClick={onClose} className="text-xs text-gray-500 hover:text-gray-700">关闭</button>
          </div>
          <div className="grid gap-3 md:grid-cols-3">
            <input value={newProject} onChange={(e) => setNewProject(e.target.value)} placeholder="项目名称，例如：DidWhat" className="rounded-lg border border-gray-200 px-3 py-2 text-sm" />
            <select value={newStatus} onChange={(e) => setNewStatus(e.target.value)} className="rounded-lg border border-gray-200 px-3 py-2 text-sm">
              <option value="completed">已完成</option>
              <option value="in_progress">进行中</option>
              <option value="blocked">阻塞</option>
              <option value="planned">计划中</option>
            </select>
            <input type="date" value={newPlannedDate} onChange={(e) => setNewPlannedDate(e.target.value)} className="rounded-lg border border-gray-200 px-3 py-2 text-sm" title="可选计划汇报日期" />
          </div>
          <textarea rows={2} value={newText} onChange={(e) => setNewText(e.target.value)} placeholder="输入具体完成的工作内容、难点或产出结果…" className="w-full rounded-lg border border-gray-200 p-3 text-sm" />
          <div className="flex justify-end gap-2">
            <button onClick={onClose} className="rounded-lg border border-gray-200 px-3 py-1.5 text-sm text-gray-700">取消</button>
            <button onClick={() => void handleAddItem()} className="rounded-lg bg-blue-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-blue-700">添加到素材库</button>
          </div>
        </section>
  );
}

