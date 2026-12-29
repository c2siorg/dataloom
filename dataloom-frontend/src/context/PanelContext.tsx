import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

interface PanelContextValue {
  /** Name of the open side panel (e.g. "FilterForm", "Logs"), or null if none. */
  activePanel: string | null;
  /** Optional initial values handed to the active panel when opened contextually. */
  panelProps?: Record<string, unknown>;
  openPanel: (name: string, initialValues?: Record<string, unknown>) => void;
  closePanel: () => void;
  /** Open the named panel, or close it if it is already the active one. */
  togglePanel: (name: string) => void;
}

const PanelContext = createContext<PanelContextValue | null>(null);

/** Access the workspace side-panel state. Must be used within a PanelProvider. */
// eslint-disable-next-line react-refresh/only-export-components
export function usePanel(): PanelContextValue {
  const context = useContext(PanelContext);
  if (!context) throw new Error("usePanel must be used within a PanelProvider");
  return context;
}

/** Tracks which side panel (transform form, Logs, Checkpoints) is open in the workspace. */
function PanelStateProvider({ children, projectId }: { children: ReactNode; projectId?: string }) {
  const [activePanel, setActivePanel] = useState<string | null>(null);
  const [panelProps, setPanelProps] = useState<Record<string, unknown> | undefined>(undefined);
  const previousProjectIdRef = useRef(projectId);

  useLayoutEffect(() => {
    if (previousProjectIdRef.current === projectId) return;
    previousProjectIdRef.current = projectId;
    setActivePanel(null);
    setPanelProps(undefined);
  }, [projectId]);

  const openPanel = useCallback((name: string, initialValues?: Record<string, unknown>) => {
    setActivePanel(name);
    setPanelProps(initialValues);
  }, []);
  const closePanel = useCallback(() => {
    setActivePanel(null);
    setPanelProps(undefined);
  }, []);
  const togglePanel = useCallback((name: string) => {
    setPanelProps(undefined);
    setActivePanel((current) => (current === name ? null : name));
  }, []);

  const value = useMemo<PanelContextValue>(
    () => ({ activePanel, panelProps, openPanel, closePanel, togglePanel }),
    [activePanel, panelProps, openPanel, closePanel, togglePanel],
  );

  return <PanelContext.Provider value={value}>{children}</PanelContext.Provider>;
}

/** Tracks the active side panel and clears it when the workspace project changes. */
export function PanelProvider({
  children,
  projectId,
}: {
  children: ReactNode;
  projectId?: string;
}) {
  return <PanelStateProvider projectId={projectId}>{children}</PanelStateProvider>;
}
