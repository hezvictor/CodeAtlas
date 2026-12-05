"use client";

import { testdataStatusLabel, testdataStatusTone } from "../../lib/oj/testdata";

export default function TestdataStatusBadge({ status, error }: { status: string; error?: string | null }) {
  // Verified/manual/legacy data is the normal state: no extra detail-page badge.
  if (["verified", "manual", "unknown"].includes(status)) return null;
  const label = testdataStatusLabel(status);
  if (!label) return null;
  return <span className={`testdata-badge ${testdataStatusTone(status)}`} title={error || label}>
    <i aria-hidden="true" />{label}
  </span>;
}
