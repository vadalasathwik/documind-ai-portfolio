import { ChevronLeft, ChevronRight } from "lucide-react";

type Props = { index: number; total: number; disabled?: boolean; onPrevious: () => void; onNext: () => void };

export function BranchSwitcher({ index, total, disabled = false, onPrevious, onNext }: Props) {
  if (total < 2) return null;
  return (
    <div className="branch-switcher" aria-label="Conversation branch">
      <button onClick={onPrevious} disabled={disabled || index <= 0} aria-label="Previous branch" title="Previous branch"><ChevronLeft size={14} /></button>
      <span>{index + 1} / {total}</span>
      <button onClick={onNext} disabled={disabled || index >= total - 1} aria-label="Next branch" title="Next branch"><ChevronRight size={14} /></button>
    </div>
  );
}
