"use client";

import { documentSubtitle, groupDocuments, retrievalHeadline, sourceCounts } from "../../lib/chat/sources";
import type { Citation, RetrievalSummary, SessionSources } from "../../lib/chat/types";

export default function SessionSourcesPanel({ sources, citations, retrieval, loading, open, onClose }: {
  sources: SessionSources;
  citations: Citation[];
  retrieval: RetrievalSummary | null;
  loading: boolean;
  open: boolean;
  onClose: () => void;
}) {
  const groups = groupDocuments(sources.documents);
  const counts = sourceCounts(sources);
  const status = retrieval?.status || "not_requested";
  return <aside className="session-sources" data-open={open} aria-label="本会话涉及的文件">
    <header className="sources-head">
      <div><h2>本会话文件</h2><p className="sources-summary">{retrievalHeadline(retrieval)}</p></div>
      <button type="button" className="chat-icon-button sources-close" onClick={onClose} aria-label="关闭文件面板">×</button>
    </header>
    {loading && <p className="sources-empty">正在加载本会话的文件…</p>}
    {!loading && counts.material + counts.code + counts.files === 0 && <p className="sources-empty">本次会话还没有读取知识库文件。</p>}
    {counts.material > 0 && <section className="source-group">
      <h3>资料 <span>{counts.material}</span></h3>
      <p className="source-group-note">所有模式都会读取</p>
      {groups.material.map(document => <article key={document.document_id} className="source-doc">
        <div className="source-doc-head"><strong>{document.title}</strong>{document.cited && <span className="source-badge">已引用</span>}</div>
        <small>{documentSubtitle(document)}</small>
        {document.quotes.length > 0 && <ul className="source-quotes">{document.quotes.map((quote, index) => <li key={`${quote.chunk_id || document.document_id}-${index}`} id={`quote-${quote.chunk_id || document.document_id}-${index}`}>{quote.quote}</li>)}</ul>}
      </article>)}
    </section>}
    {counts.code > 0 && <section className="source-group code">
      <h3>代码风格参考 <span>{counts.code}</span></h3>
      <p className="source-group-note">仅在 ACM 解题时读取，只模仿写法</p>
      {groups.code.map(document => <article key={document.document_id} className="source-doc">
        <div className="source-doc-head"><strong>{document.title}</strong><span className="source-badge muted">风格</span></div>
        <small>{documentSubtitle(document)}</small>
      </article>)}
    </section>}
    {counts.files > 0 && <section className="source-group files">
      <h3>临时文件 <span>{counts.files}</span></h3>
      <p className="source-group-note">只在本会话生效</p>
      {sources.temporary_files.map(file => <article key={file.id} className="source-doc">
        <div className="source-doc-head"><strong>{file.original_filename || file.title || "临时文件"}</strong></div>
        <small>{file.status === "ready" ? "全文已就绪 · 仅缓存于本会话" : file.status || "等待处理"}</small>
      </article>)}
    </section>}
    <section className="source-group citations">
      <h3>本次回答引用 <span>{citations.length}</span></h3>
      {status === "failed" && <p className="source-warning">本次知识库检索失败，回答基于其余输入。</p>}
      {status === "no_hit" && <p className="source-warning">本次没有命中资料，回答基于其余输入。</p>}
      {citations.length === 0 && <p className="sources-empty">本次回答没有引用知识库片段。</p>}
      {citations.map((citation, index) => <article key={`${citation.chunk_id}-${index}`} id={`cite-${citation.chunk_id}`} className="source-citation">
        <div className="source-doc-head"><strong>{citation.document_title || "知识库文档"}</strong><span className="source-rank">[{index + 1}]</span></div>
        <small>{citation.kind === "code" ? "代码" : "资料"}{citation.file_name ? ` · ${citation.file_name}` : ""}{typeof citation.locator?.page === "number" ? ` · 第 ${citation.locator.page} 页` : ""} · 分值 {citation.score.toFixed(4)}</small>
        <p>{citation.quote}</p>
        {citation.source_deleted && <span className="source-warning">源内容已清理，仅保留引用摘要</span>}
      </article>)}
    </section>
  </aside>;
}
