import { createElement } from "react";
import { act, create } from "react-test-renderer";
import { expect, it, vi } from "vitest";
import { ReportEvidenceIssues } from "../src/components/ReportEvidenceIssues";

it("opens the affected session and preserves warnings from historical drafts", () => {
  const onOpen = vi.fn();
  let renderer!: ReturnType<typeof create>;
  act(() => { renderer = create(createElement(ReportEvidenceIssues, { issues: [{
    project_id: "a".repeat(32), project_name: "Project", uid: "b".repeat(20), title: "Missing dates",
    dated_message_count: 0, undated_message_count: 467, evidence_incomplete: false,
    sources: [{ source_id: "agy:fixture", tool: "agy", instance: "default", extraction: "protobuf_wire_heuristic", date_precision: "file-mtime", evidence_incomplete: false }],
  }], onOpen })); });
  act(() => renderer.root.findByType("button").props.onClick());
  expect(onOpen).toHaveBeenCalledWith("b".repeat(20));
  act(() => renderer.update(createElement(ReportEvidenceIssues, { issues: [], warnings: ["手动快照内容需重新确认"], onOpen })));
  expect(renderer.root.findByType("summary").children).toContain("生成提示");
  expect(renderer.root.findByType("p").children).toContain("手动快照内容需重新确认");
  act(() => renderer.unmount());
});
