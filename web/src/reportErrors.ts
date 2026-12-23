export function reportErrorMessage(error: { code: string; message: string } | null, fallback = "尚未执行") {
  if (!error) return fallback;
  const messages: Record<string, string> = {
    call_budget: "调用预算已用完。补足预算并明确继续后，只补做缺失部分。",
    outbound_disabled: "证据发送已关闭；已保存成果保留，重新授权后才能继续。",
    provider_timeout: "该项目请求超时，可只重试缺失项目。",
    stale_input: "所选材料已变化，需要重新核对这个项目。",
    stale_snapshot: "已确认日稿已变化，需要重新核对这个项目。",
    paused: "已暂停，明确继续后补做缺失步骤。",
  };
  return messages[error.code] || error.message;
}
