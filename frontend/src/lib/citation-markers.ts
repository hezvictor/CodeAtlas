const MARKER = /\[cite:([^\]]+)\]/g;

/** Turn [cite:UUID] markers into numbered links anchored at the session source panel. */
export function decorateCitationMarkers(content: string): string {
  const numbers = new Map<string, number>();
  let next = 1;
  return content.replace(MARKER, (_match, identifier: string) => {
    const key = identifier.trim();
    if (!numbers.has(key)) numbers.set(key, next++);
    return `[${numbers.get(key)}](#cite-${encodeURIComponent(key)})`;
  });
}
