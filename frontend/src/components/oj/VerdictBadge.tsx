import { statusInfo } from "../../lib/oj/status";

export default function VerdictBadge({ status, short = false }: { status: number; short?: boolean }) {
  const info = statusInfo(status);
  return (
    <span className={`oj-status oj-status--${info.tone}`} title={info.label}>
      {short ? info.short : `${info.short} · ${info.label}`}
    </span>
  );
}
