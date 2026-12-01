import { useState, type DragEvent } from "react";
import { LuArrowDown, LuArrowUp, LuEye, LuGripVertical, LuWorkflow, LuX } from "react-icons/lu";
import { usePipelineDraft } from "../../context/PipelineDraftContext";
import { StepRail, StepText } from "./StepText";

export interface DraftSequenceProps {
  selectedIndex?: number | null;
  onSelectStep?: (index: number) => void;
}

/** The ordered draft sequence with drag-and-drop and keyboard-accessible reorder/preview controls. */
export function DraftSequence({ selectedIndex = null, onSelectStep }: DraftSequenceProps) {
  const { steps, removeStep, moveStep, reorderStep } = usePipelineDraft();
  const [draggedIndex, setDraggedIndex] = useState<number | null>(null);
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null);

  if (steps.length === 0) {
    return (
      <div className="flex h-full min-h-[9rem] flex-col items-center justify-center rounded-md border border-dashed border-app-border px-3 py-6 text-center">
        <LuWorkflow className="mb-2 h-6 w-6 text-muted-foreground" />
        <p className="text-xs text-muted-foreground">
          Your pipeline is empty. Add steps from the left to build it.
        </p>
      </div>
    );
  }

  const handleDragStart = (e: DragEvent<HTMLLIElement>, index: number) => {
    setDraggedIndex(index);
    e.dataTransfer?.setData("text/plain", String(index));
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
    }
  };

  const handleDragOver = (e: DragEvent<HTMLLIElement>, index: number) => {
    e.preventDefault();
    if (dragOverIndex !== index) {
      setDragOverIndex(index);
    }
  };

  const handleDrop = (e: DragEvent<HTMLLIElement>, toIndex: number) => {
    e.preventDefault();
    const raw = e.dataTransfer?.getData("text/plain");
    const fromIndex = draggedIndex ?? (raw ? Number.parseInt(raw, 10) : -1);
    if (!Number.isNaN(fromIndex) && fromIndex >= 0 && fromIndex !== toIndex) {
      reorderStep(fromIndex, toIndex);
    }
    setDraggedIndex(null);
    setDragOverIndex(null);
  };

  const handleDragEnd = () => {
    setDraggedIndex(null);
    setDragOverIndex(null);
  };

  return (
    <ol>
      {steps.map((step, index) => {
        const isSelected = selectedIndex === index;
        const isDragTarget = dragOverIndex === index && draggedIndex !== index;
        return (
          <li
            key={step.id}
            draggable
            onDragStart={(e) => handleDragStart(e, index)}
            onDragOver={(e) => handleDragOver(e, index)}
            onDrop={(e) => handleDrop(e, index)}
            onDragEnd={handleDragEnd}
            className="flex gap-3 pb-2 last:pb-0"
          >
            <StepRail index={index} last={index === steps.length - 1} />
            <div
              className={`flex flex-1 items-center gap-2 rounded-md border px-3 py-2 transition-colors ${
                isDragTarget
                  ? "border-primary bg-surface-hover"
                  : isSelected
                    ? "border-primary/70 bg-surface-hover/60"
                    : "border-app-border"
              }`}
            >
              <span
                className="cursor-grab text-muted-foreground active:cursor-grabbing"
                title="Drag to reorder"
                aria-hidden="true"
              >
                <LuGripVertical className="h-4 w-4" />
              </span>
              <StepText
                actionType={step.action_type}
                details={step.action_details}
                source={step.source}
              />
              <div className="ml-auto flex items-center gap-0.5">
                {onSelectStep && (
                  <button
                    type="button"
                    aria-label={`Preview step ${index + 1}`}
                    aria-pressed={isSelected}
                    onClick={() => onSelectStep(index)}
                    className={`rounded p-1 hover:bg-surface-hover ${
                      isSelected ? "text-primary" : "text-muted-foreground"
                    }`}
                    title="Preview data after this step"
                  >
                    <LuEye className="h-4 w-4" />
                  </button>
                )}
                <button
                  type="button"
                  aria-label="Move step up"
                  disabled={index === 0}
                  onClick={() => moveStep(step.id, -1)}
                  className="rounded p-1 text-muted-foreground hover:bg-surface-hover disabled:opacity-30"
                >
                  <LuArrowUp className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  aria-label="Move step down"
                  disabled={index === steps.length - 1}
                  onClick={() => moveStep(step.id, 1)}
                  className="rounded p-1 text-muted-foreground hover:bg-surface-hover disabled:opacity-30"
                >
                  <LuArrowDown className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  aria-label="Remove step"
                  onClick={() => removeStep(step.id)}
                  className="rounded p-1 text-muted-foreground hover:bg-surface-hover"
                >
                  <LuX className="h-4 w-4" />
                </button>
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
