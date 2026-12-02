"use client";

import { useState } from "react";
import { CHAT_MODE_DESCRIPTIONS, CHAT_MODE_LABELS, type ChatMode } from "../../lib/chat/types";

const MODES: ChatMode[] = ["normal", "acm_analysis", "acm_solution"];

export default function ModeSwitcher({ mode, disabled = false, onChange }: { mode: ChatMode; disabled?: boolean; onChange: (mode: ChatMode) => void }) {
  const [open, setOpen] = useState(false);
  return <div className="mode-switch">
    <button type="button" className="mode-switch-trigger" aria-haspopup="menu" aria-expanded={open} disabled={disabled} onClick={() => setOpen(value => !value)}>
      <span className="mode-switch-label">{CHAT_MODE_LABELS[mode]}</span>
      <span aria-hidden="true">⌄</span>
    </button>
    {open && !disabled && <div className="mode-switch-menu" role="menu">
      {MODES.map(value => <button key={value} type="button" role="menuitemradio" aria-checked={value === mode} className={value === mode ? "selected" : ""} onClick={() => { onChange(value); setOpen(false); }}>
        <strong>{CHAT_MODE_LABELS[value]}</strong><small>{CHAT_MODE_DESCRIPTIONS[value]}</small>
      </button>)}
    </div>}
  </div>;
}
