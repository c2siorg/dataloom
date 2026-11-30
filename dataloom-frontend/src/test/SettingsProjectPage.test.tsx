import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import SettingsProjectPage from "../pages/settings/SettingsProjectPage";
import * as projectsApi from "../api/projects";

const { mockShowToast } = vi.hoisted(() => ({ mockShowToast: vi.fn() }));

vi.mock("../context/ToastContext", () => ({
  useToast: () => ({
    showToast: mockShowToast,
  }),
}));

vi.mock("../api/projects", () => ({
  getProjectMeta: vi.fn(),
  updateProject: vi.fn(),
}));

vi.mock("../api", () => ({
  deleteProject: vi.fn(),
}));

vi.mock("react-router-dom", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-router-dom")>();
  return { ...actual, useParams: vi.fn() };
});

const mockProject = {
  project_id: "proj-1",
  name: "Test Project",
  description: "Test description",
  last_modified: "2026-01-01T00:00:00",
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(projectsApi.getProjectMeta).mockResolvedValue(mockProject);
  vi.mocked(useParams).mockReturnValue({ projectId: "proj-1" });
});

const renderPage = () =>
  render(
    <MemoryRouter initialEntries={["/settings/projects/proj-1"]}>
      <Routes>
        <Route path="/settings/projects/:projectId" element={<SettingsProjectPage />} />
      </Routes>
    </MemoryRouter>,
  );

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

describe("SettingsProjectPage", () => {
  it("renders project name and description from API", async () => {
    renderPage();

    expect(await screen.findByDisplayValue("Test Project")).toBeInTheDocument();
    expect(screen.getByDisplayValue("Test description")).toBeInTheDocument();
  });

  it("does not let an earlier project's metadata overwrite the current route", async () => {
    const projectA = deferred<typeof mockProject>();
    const projectB = deferred<typeof mockProject>();
    vi.mocked(projectsApi.getProjectMeta).mockImplementation((projectId) =>
      projectId === "proj-1" ? projectA.promise : projectB.promise,
    );

    const view = render(<SettingsProjectPage />, { wrapper: MemoryRouter });
    vi.mocked(useParams).mockReturnValue({ projectId: "proj-2" });
    view.rerender(<SettingsProjectPage />);
    await waitFor(() => expect(projectsApi.getProjectMeta).toHaveBeenCalledTimes(2));
    expect(projectsApi.getProjectMeta).toHaveBeenNthCalledWith(1, "proj-1");
    expect(projectsApi.getProjectMeta).toHaveBeenNthCalledWith(2, "proj-2");

    await act(async () => {
      projectB.resolve({
        ...mockProject,
        project_id: "proj-2",
        name: "Project B",
        description: "B details",
      });
      await projectB.promise;
    });
    expect(await screen.findByDisplayValue("Project B")).toBeInTheDocument();

    await act(async () => {
      projectA.resolve({ ...mockProject, name: "Project A", description: "A details" });
      await projectA.promise;
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(screen.getByDisplayValue("Project B")).toBeInTheDocument();
    expect(screen.getByDisplayValue("B details")).toBeInTheDocument();
  });

  it("calls updateProject with only name on save name", async () => {
    vi.mocked(projectsApi.updateProject).mockResolvedValue({});

    renderPage();

    const nameInput = await screen.findByPlaceholderText("Project name");

    fireEvent.change(nameInput, {
      target: { value: "New Name" },
    });

    expect(nameInput).toHaveValue("New Name");

    fireEvent.click(screen.getByRole("button", { name: /save name/i }));

    expect(projectsApi.updateProject).toHaveBeenCalledWith("proj-1", {
      name: "New Name",
    });
  });
  it("calls updateProject with only description on save description", async () => {
    vi.mocked(projectsApi.updateProject).mockResolvedValue({});

    renderPage();

    const descriptionInput = await screen.findByPlaceholderText(
      "Brief description of this dataset",
    );

    fireEvent.change(descriptionInput, {
      target: { value: "New desc" },
    });

    expect(descriptionInput).toHaveValue("New desc");

    fireEvent.click(screen.getByRole("button", { name: /save description/i }));

    expect(projectsApi.updateProject).toHaveBeenCalledWith("proj-1", {
      description: "New desc",
    });
  });
});
