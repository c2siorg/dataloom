import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DraftSequence } from "../DraftSequence";
import type { DraftStep } from "../../../context/PipelineDraftContext";

const mockMoveStep = vi.fn();
const mockRemoveStep = vi.fn();
const mockReorderStep = vi.fn();

const sampleSteps: DraftStep[] = [
  {
    id: "1",
    action_type: "filter",
    action_details: { parameters: { column: "age", condition: ">", value: "25" } },
    source: "manual",
  },
  {
    id: "2",
    action_type: "sort",
    action_details: { sort_params: { column: "name", ascending: true } },
    source: "manual",
  },
];

vi.mock("../../../context/PipelineDraftContext", () => ({
  usePipelineDraft: () => ({
    steps: sampleSteps,
    addStep: vi.fn(),
    removeStep: mockRemoveStep,
    moveStep: mockMoveStep,
    reorderStep: mockReorderStep,
    clearDraft: vi.fn(),
  }),
}));

describe("DraftSequence", () => {
  it("supports drag-and-drop reordering alongside up/down buttons", () => {
    render(<DraftSequence />);
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(2);

    fireEvent.dragStart(items[0]!);
    fireEvent.dragOver(items[1]!);
    fireEvent.drop(items[1]!);
    expect(mockReorderStep).toHaveBeenCalledWith(0, 1);

    fireEvent.click(screen.getAllByRole("button", { name: "Move step down" })[0]!);
    expect(mockMoveStep).toHaveBeenCalledWith("1", 1);
  });

  it("invokes onSelectStep when Preview step button is clicked", () => {
    const onSelectStep = vi.fn();
    render(<DraftSequence selectedIndex={0} onSelectStep={onSelectStep} />);
    const previewBtn = screen.getByRole("button", { name: "Preview step 2" });
    fireEvent.click(previewBtn);
    expect(onSelectStep).toHaveBeenCalledWith(1);
  });
});
