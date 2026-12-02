/**
 * Pure helpers for the chat composer: mention detection and chip removal.
 * They are deliberately DOM-free so they can be unit-tested with node:test.
 */

export type MentionState = { start: number; query: string };

const MAX_MENTION_QUERY = 20;

/**
 * Detect an active `@题目` mention before the caret.
 * A mention only starts at the beginning of a line or after whitespace, so an
 * email address such as `me@example.com` never opens the picker.
 */
export function detectMention(value: string, caret: number): MentionState | null {
  const position = Math.max(0, Math.min(caret, value.length));
  const before = value.slice(0, position);
  const at = before.lastIndexOf("@");
  if (at < 0) return null;
  if (at > 0 && !/\s/.test(before[at - 1])) return null;
  const query = before.slice(at + 1);
  if (query.length > MAX_MENTION_QUERY) return null;
  if (/[\s@]/.test(query)) return null;
  return { start: at, query };
}

/** Remove the typed `@query` token, leaving the rest of the text untouched. */
export function applyMention(value: string, mention: MentionState): string {
  const end = mention.start + 1 + mention.query.length;
  const rest = value.slice(end);
  const head = value.slice(0, mention.start);
  let next = head + rest;
  next = next.replace(/[ \t]{2,}/g, " ").replace(/\n{3,}/g, "\n\n");
  // A mention removed from either edge should not leave dangling spaces.
  if (mention.start === 0) next = next.replace(/^[ \t]+/, "");
  if (end >= value.length) next = next.replace(/[ \t]+$/, "");
  return next;
}

/** Insert a literal "@" at the caret (toolbar button). */
export function insertMentionTrigger(value: string, caret: number): { value: string; caret: number } {
  const position = Math.max(0, Math.min(caret, value.length));
  return {
    value: `${value.slice(0, position)}@${value.slice(position)}`,
    caret: position + 1,
  };
}

export type ComposerChips = {
  problemTitle?: string;
  languageLabel?: string;
  fileCount: number;
};

export function composerSummary(chips: ComposerChips): string {
  const parts: string[] = [];
  if (chips.problemTitle) parts.push(`@${chips.problemTitle}`);
  if (chips.languageLabel) parts.push(chips.languageLabel);
  if (chips.fileCount > 0) parts.push(`${chips.fileCount} 个临时文件`);
  return parts.join(" · ");
}
