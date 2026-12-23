import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReportSettingsView } from "../src/components/ReportSettingsView";
import {
  deleteReportProvider,
  fetchReportSettings,
  probeReportModels,
  saveReportSettings,
  selectReportModels,
  testReportProvider,
  upsertReportProvider,
} from "../src/reportApi";
import type { ReportSettings } from "../src/reportTypes";
import { settings } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({
  fetchReportSettings: vi.fn(),
  saveReportSettings: vi.fn(),
  testReportProvider: vi.fn(),
  upsertReportProvider: vi.fn(),
  deleteReportProvider: vi.fn(),
  probeReportModels: vi.fn(),
  selectReportModels: vi.fn(),
}));

let renderer: ReactTestRenderer;

const multiProviderSettings: ReportSettings = {
  ...settings,
  extraction_provider: "acme",
  writing_provider: "acme",
  extraction_model: "glm-flash",
  writing_model: "glm-flash",
  providers: {
    acme: {
      display_name: "Acme API",
      protocol: "anthropic",
      base_url: "https://api.example.com/v1",
      api_key_env: "ACME_API_KEY",
      credential_source: "dsh_credentials",
      dsh_home: "",
      openai_token_parameter: "max_completion_tokens",
      anthropic_version: "2023-06-01",
      models: [{ id: "glm-flash", name: "glm-flash" }, { id: "qwen", name: "qwen" }],
    },
    relay: {
      display_name: "Company Relay",
      protocol: "openai",
      base_url: "https://relay.example/v1",
      api_key_env: "RELAY_API_KEY",
      credential_source: "didwhat_credentials",
      dsh_home: "",
      openai_token_parameter: "max_completion_tokens",
      anthropic_version: "2023-06-01",
      models: [{ id: "deepseek-chat", name: "DeepSeek Chat" }],
    },
  },
  effective_providers: undefined,
  effective_extraction_provider: "acme",
  effective_writing_provider: "acme",
  provider_statuses: {
    acme: {
      ref: "ACME_API_KEY",
      credential_source: "dsh_credentials",
      configured: true,
      source: "dsh_credentials",
      masked_preview: "sk-acme1••••••••abcd",
      stored_present: true,
      env_present: false,
      error: null,
    },
    relay: {
      ref: "RELAY_API_KEY",
      credential_source: "didwhat_credentials",
      configured: true,
      source: "stored",
      masked_preview: "sk-relay••••••••wxyz",
      stored_present: true,
      env_present: false,
      error: null,
    },
  },
  providers_synthesized: false,
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(fetchReportSettings).mockResolvedValue(multiProviderSettings);
  vi.mocked(saveReportSettings).mockImplementation(async (value) => ({ ...multiProviderSettings, ...value }));
  vi.mocked(selectReportModels).mockImplementation(async (sel) => ({
    ...multiProviderSettings,
    extraction_provider: sel.extraction_provider ?? multiProviderSettings.extraction_provider,
    extraction_model: sel.extraction_model ?? multiProviderSettings.extraction_model,
    writing_provider: sel.writing_provider ?? multiProviderSettings.writing_provider,
    writing_model: sel.writing_model ?? multiProviderSettings.writing_model,
    effective_extraction_provider: sel.extraction_provider ?? multiProviderSettings.effective_extraction_provider,
    effective_writing_provider: sel.writing_provider ?? multiProviderSettings.effective_writing_provider,
  }));
  vi.mocked(upsertReportProvider).mockImplementation(async (pid, cfg) => ({
    ...multiProviderSettings,
    providers: { ...multiProviderSettings.providers, [pid]: cfg },
  }));
  vi.mocked(deleteReportProvider).mockResolvedValue({
    ...multiProviderSettings,
    providers: { acme: multiProviderSettings.providers!.acme },
  });
  vi.mocked(probeReportModels).mockResolvedValue({
    models: [{ id: "probed-a", name: "probed-a" }, { id: "probed-b", name: "probed-b" }],
  });
  vi.mocked(testReportProvider).mockResolvedValue({ ok: true, requested_model: "glm-flash", model: "acme-model" });
});

afterEach(() => { act(() => renderer?.unmount()); });

it("renders provider cards with masked keys and supports instant slot switching", async () => {
  await act(async () => { renderer = create(createElement(ReportSettingsView)); });
  const text = JSON.stringify(renderer.toJSON());
  expect(text).toContain("Acme API");
  expect(text).toContain("Company Relay");
  expect(text).toContain("sk-acme1••••••••abcd");
  expect(text).toContain("sk-relay••••••••wxyz");

  const wrtSelect = renderer.root.findByProps({ "aria-label": "当前撰写供应商" });
  await act(async () => {
    wrtSelect.props.onChange({ target: { value: "relay" } });
  });
  expect(selectReportModels).toHaveBeenCalledWith({
    writing_provider: "relay",
    writing_model: "deepseek-chat",
  });
});

function buttonText(node: { children: Array<string | { children?: unknown[] }> }): string {
  return node.children.map((c) => (typeof c === "string" ? c : "")).join("");
}

it("adds a custom provider with write-only API key and probed models, and deletes a provider", async () => {
  await act(async () => { renderer = create(createElement(ReportSettingsView)); });
  const addButton = renderer.root.findAllByType("button").find((b) => buttonText(b).includes("添加自定义模型 API"));
  expect(addButton).toBeTruthy();
  act(() => { addButton!.props.onClick(); });

  act(() => {
    renderer.root.findByProps({ "aria-label": "Provider ID" }).props.onChange({ target: { value: "ollama-local" } });
    renderer.root.findByProps({ "aria-label": "供应商显示名称" }).props.onChange({ target: { value: "Ollama Local" } });
    renderer.root.findByProps({ "aria-label": "自定义 API 基础 URL" }).props.onChange({ target: { value: "http://127.0.0.1:11434/v1" } });
    renderer.root.findByProps({ "aria-label": "API 密钥输入" }).props.onChange({ target: { value: "sk-local-1234567890abcdef" } });
  });

  // Probe available models and add via checkbox picker
  const probeBtn = renderer.root.findAllByType("button").find((b) => buttonText(b).includes("获取可用模型"));
  await act(async () => { await probeBtn!.props.onClick(); });
  expect(probeReportModels).toHaveBeenCalledOnce();

  const checkboxes = renderer.root.findAllByProps({ type: "checkbox" });
  const probedCheckbox = checkboxes.find((c) => !c.props["aria-label"] && c.props.checked === false);
  act(() => { probedCheckbox!.props.onChange({ target: { checked: true } }); });

  const applyProbeBtn = renderer.root.findAllByType("button").find((b) => buttonText(b).includes("更新列表"));
  act(() => { applyProbeBtn!.props.onClick(); });

  // Submit custom provider form (first form is ProviderEditorCard)
  const forms = renderer.root.findAllByType("form");
  await act(async () => { await forms[0].props.onSubmit({ preventDefault: vi.fn() }); });
  expect(upsertReportProvider).toHaveBeenCalledWith(
    "ollama-local",
    expect.objectContaining({
      display_name: "Ollama Local",
      base_url: "http://127.0.0.1:11434/v1",
      api_key_env: "OLLAMA_LOCAL_API_KEY",
      credential_source: "didwhat_credentials",
      models: [{ id: "probed-a", name: "probed-a" }],
    }),
    expect.objectContaining({ api_key: "sk-local-1234567890abcdef" }),
  );

  // Delete provider card
  const delBtn = renderer.root.findByProps({ "aria-label": "删除供应商 relay" });
  await act(async () => { await delBtn.props.onClick(); });
  expect(deleteReportProvider).toHaveBeenCalledWith("relay");
});
