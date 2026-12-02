import { documentProgress, type KnowledgeDocument } from "../../lib/knowledge";

export default function DocumentStatus({ document }: { document: KnowledgeDocument }) {
  const progress = documentProgress(document);
  return <div className={`doc-status ${progress.failed ? "failed" : ""}`} role="status">
    <span className="doc-status-label">{progress.label}</span>
    {progress.percent !== undefined && <span className="doc-status-bar" aria-hidden="true"><i style={{ width: `${progress.percent}%` }} /></span>}
    <small>{progress.detail}</small>
  </div>;
}
