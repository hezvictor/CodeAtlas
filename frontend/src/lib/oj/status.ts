export type StatusTone = "ac" | "wa" | "tle" | "mle" | "ole" | "re" | "ce" | "se" | "waiting" | "running" | "ignored";

export const STATUS: Record<number, { short: string; label: string; tone: StatusTone }> = {
  0: { short: "WAIT", label: "等待评测", tone: "waiting" },
  1: { short: "AC", label: "答案正确", tone: "ac" },
  2: { short: "WA", label: "答案错误", tone: "wa" },
  3: { short: "TLE", label: "运行超时", tone: "tle" },
  4: { short: "MLE", label: "内存超限", tone: "mle" },
  5: { short: "OLE", label: "输出超限", tone: "ole" },
  6: { short: "RE", label: "运行错误", tone: "re" },
  7: { short: "CE", label: "编译错误", tone: "ce" },
  8: { short: "SE", label: "系统错误", tone: "se" },
  9: { short: "CANCEL", label: "已取消", tone: "ignored" },
  10: { short: "ERR", label: "未知错误", tone: "se" },
  20: { short: "RUN", label: "运行中", tone: "running" },
  21: { short: "COMP", label: "编译中", tone: "running" },
  22: { short: "FETCH", label: "读取数据", tone: "running" },
  30: { short: "IGN", label: "已忽略", tone: "ignored" },
  31: { short: "FE", label: "格式错误", tone: "se" },
};

export const TERMINAL_STATUS = new Set([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 30, 31]);

export function statusInfo(code: number) {
  return STATUS[code] || { short: String(code), label: "未知状态", tone: "se" as StatusTone };
}

export function statusShort(code: number): string {
  return statusInfo(code).short;
}

export function statusLabel(code: number): string {
  return statusInfo(code).label;
}

export function statusTone(code: number): StatusTone {
  return statusInfo(code).tone;
}

export function isTerminal(code: number): boolean {
  return TERMINAL_STATUS.has(code);
}

export function isRunning(code: number): boolean {
  return code === 0 || code === 20 || code === 21 || code === 22;
}

export function languageLabel(id: string): string {
  if (id === "cpp17") return "C++17";
  if (id === "python3") return "Python 3";
  return id;
}
