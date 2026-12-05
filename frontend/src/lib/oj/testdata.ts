export type TestdataStatus = "unknown" | "missing" | "unverified" | "verifying" | "verified" | "invalid" | "manual" | string;

export function testdataStatusLabel(status: string): string {
  return ({
    missing: "无测试数据",
    unverified: "测试数据未校验",
    verifying: "测试数据校验中",
    invalid: "测试数据校验失败",
    verified: "测试数据已校验",
    manual: "人工测试数据",
    unknown: "",
  } as Record<string, string>)[status] || "";
}

export function testdataStatusTone(status: string): "ready" | "warning" | "error" | "idle" {
  if (status === "verified" || status === "manual" || status === "unknown") return "ready";
  if (status === "unverified" || status === "missing") return "warning";
  if (status === "invalid") return "error";
  return "idle";
}

export function testdataBlocksSubmit(status: string): boolean {
  return status === "missing" || status === "invalid" || status === "verifying";
}

export function testdataNeedsWarning(status: string): boolean {
  return status === "unverified";
}

export function testdataSubmitHint(status: string): string {
  if (status === "missing") return "该题还没有测试数据，无法提交评测；可以先用自定义输入运行自测。";
  if (status === "invalid") return "该题测试数据校验未通过，已禁用提交评测；请修正测试数据或重新校验。";
  if (status === "verifying") return "该题测试数据正在校验，暂时不能提交评测。";
  if (status === "unverified") return "该题测试数据尚未校验，评测结果可能不准确。确定继续提交吗？";
  return "";
}
