export function ChatIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5.5h16v10H8l-4 3.5z" /><path d="M8 9h8M8 12h5" /></svg>;
}

export function EmbeddingIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 3 7.5 12 12l9-4.5z" /><path d="m3 12 9 4.5 9-4.5M3 16.5 12 21l9-4.5" /></svg>;
}

export function RerankerIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7h14M5 12h9M5 17h5" /><path d="m17 14 2 2 3-4" /></svg>;
}

export function PlusIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>;
}

export function TestIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12h4l2-5 4 10 2-5h4" /></svg>;
}

export function EditIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 20 4.5-1 10-10-3.5-3.5-10 10z" /><path d="m13 6.5 3.5 3.5" /></svg>;
}

export function TrashIcon() {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7h14M9 7V5h6v2M7 7l1 13h8l1-13M10 11v5M14 11v5" /></svg>;
}

export function KindIcon({ kind }: { kind: "chat" | "embedding" | "reranker" }) {
  if (kind === "embedding") return <EmbeddingIcon />;
  if (kind === "reranker") return <RerankerIcon />;
  return <ChatIcon />;
}
