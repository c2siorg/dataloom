import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PanelProvider } from "../context/PanelContext";

function ProjectPanel({ projectId }: { projectId: string }) {
  return (
    <PanelProvider projectId={projectId}>
      <TransformSelection />
    </PanelProvider>
  );
}

function TransformSelection() {
  const [column, setColumn] = useState("");
  return (
    <label>
      Column
      <input
        aria-label="Column"
        value={column}
        onChange={(event) => setColumn(event.target.value)}
      />
    </label>
  );
}

describe("PanelProvider project navigation", () => {
  it("remounts panel form state when the project changes", () => {
    const view = render(<ProjectPanel projectId="project-a" />);
    fireEvent.change(screen.getByRole("textbox", { name: "Column" }), {
      target: { value: "A-only" },
    });

    view.rerender(<ProjectPanel projectId="project-b" />);

    expect(screen.getByRole("textbox", { name: "Column" })).toHaveValue("");
  });
});
