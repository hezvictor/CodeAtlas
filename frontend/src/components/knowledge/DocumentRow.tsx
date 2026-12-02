import DocumentStatus from "./DocumentStatus";
import { KIND_LABELS, type KnowledgeDocument } from "../../lib/knowledge";

export default function DocumentRow({ document, onPreview, onMove, onDelete }: {
  document: KnowledgeDocument;
  onPreview: (document: KnowledgeDocument) => void;
  onMove: (document: KnowledgeDocument) => void;
  onDelete: (document: KnowledgeDocument) => void;
}) {
  const version = document.active_version || document.latest_version;
  const extension = version?.extension?.replace(".", "").toUpperCase() || "DOC";
  const size = version ? `${Math.max(1, Math.ceil(version.size_bytes / 1024))} KB` : "";
  const deleted = Boolean(document.deleted_at);
  return <article className={`kb-row ${deleted ? "deleted" : ""}`}>
    <div className="kb-glyph" aria-hidden="true">{extension}</div>
    <div className="kb-row-main">
      <strong>{document.title}</strong>
      <small>{version?.original_filename || "—"}{size ? ` · ${size}` : ""} · {KIND_LABELS[document.kind]}</small>
      <DocumentStatus document={document} />
    </div>
    <div className="kb-row-actions">
      {!deleted && <button type="button" className="kb-action" onClick={() => onPreview(document)}>预览</button>}
      {!deleted && <button type="button" className="kb-action" onClick={() => onMove(document)}>移到{document.kind === "material" ? "代码" : "资料"}</button>}
      {!deleted && <button type="button" className="kb-action danger" onClick={() => onDelete(document)}>删除</button>}
    </div>
  </article>;
}
