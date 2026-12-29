import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PanelProvider, usePanel } from "../context/PanelContext";

function ProjectPanel({ projectId }: { projectId: string }) {
  return (
    <PanelProvider projectId={projectId}>
      <TransformSelection />
    </PanelProvider>
  );
}

function TransformSelection() {
  const { activePanel, openPanel } = usePanel();
  const [column, setColumn] = useState("");
  return (
    <>
      <label>
        Column
        <input
          aria-label="Column"
          value={column}
          onChange={(event) => setColumn(event.target.value)}
        />
      </label>
      <button onClick={() => openPanel("FilterForm")}>Open panel</button>
      <output data-testid="active-panel">{activePanel ?? "closed"}</output>
    </>
  );
}

describe("PanelProvider project navigation", () => {
  it("resets panel state without remounting the workspace subtree", () => {
    const view = render(<ProjectPanel projectId="project-a" />);
    fireEvent.change(screen.getByRole("textbox", { name: "Column" }), {
      target: { value: "A-only" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Open panel" }));
    expect(screen.getByTestId("active-panel")).toHaveTextContent("FilterForm");

    view.rerender(<ProjectPanel projectId="project-b" />);

    expect(screen.getByRole("textbox", { name: "Column" })).toHaveValue("A-only");
    expect(screen.getByTestId("active-panel")).toHaveTextContent("closed");
  });
});
