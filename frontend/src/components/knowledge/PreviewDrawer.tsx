"use client";

export default function PreviewDrawer({ title, text, loading, onClose }: { title: string; text: string; loading: boolean; onClose: () => void }) {
  return <>
    <button type="button" className="kb-scrim" aria-label="关闭预览" onClick={onClose} />
    <aside className="kb-preview" aria-label={`${title} 预览`}>
      <header className="kb-preview-head"><div><span className="eyebrow">PREVIEW</span><h2>{title}</h2></div><button type="button" className="dialog-close" onClick={onClose} aria-label="关闭预览">×</button></header>
      {loading ? <p className="muted">正在读取提取文本…</p> : text ? <pre>{text}</pre> : <p className="muted">尚无可预览的文本，请查看文档处理状态。</p>}
    </aside>
  </>;
}
