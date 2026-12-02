import { KIND_DESCRIPTIONS, KIND_LABELS, type KnowledgeKind } from "../../lib/knowledge";

export default function KnowledgeTabs({ kind, counts, onChange }: {
  kind: KnowledgeKind;
  counts: Record<KnowledgeKind, number>;
  onChange: (kind: KnowledgeKind) => void;
}) {
  return <div className="kb-tabs" role="tablist" aria-label="知识库分类">
    {(Object.keys(KIND_LABELS) as KnowledgeKind[]).map(value => <button key={value} type="button" role="tab" aria-selected={value === kind} className={value === kind ? "active" : ""} onClick={() => onChange(value)}>
      <span className="kb-tab-title">{KIND_LABELS[value]}<b>{counts[value]}</b></span>
      <small>{KIND_DESCRIPTIONS[value]}</small>
    </button>)}
  </div>;
}
