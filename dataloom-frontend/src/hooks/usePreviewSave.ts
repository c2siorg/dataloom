import { useState, useCallback, useLayoutEffect, useRef } from "react";
import { transformProject } from "../api";
import { useProjectContext } from "../context/ProjectContext";
import { useHistoryRefresh } from "../context/HistoryRefreshContext";

interface PreviewSaveOptions {
  clearError: () => void;
  handleError: (err: unknown) => void;
  onClose: () => void;
}

/**
 * Shared hook that encapsulates the Save-Changes logic used by every
 * preview-before-persist form (FilterForm, SampleRowsForm, etc.).
 *
 * Returns { saving, handleSave } — wire `handleSave` to the Save button and
 * use `saving` to disable UI while the request is in flight.
 */
const usePreviewSave = ({ clearError, handleError, onClose }: PreviewSaveOptions) => {
  const { projectId, confirmPreview, refreshProject, markDataChanged, pageSize, pendingTransform } =
    useProjectContext();
  const { refreshLogs } = useHistoryRefresh();
  const [saving, setSaving] = useState(false);
  const isActiveRef = useRef(true);
  const currentProjectIdRef = useRef(projectId);
  const previousProjectIdRef = useRef(projectId);
  const saveOperationSequenceRef = useRef(0);
  const currentSaveOperationRef = useRef<number | null>(null);
  currentProjectIdRef.current = projectId;

  useLayoutEffect(() => {
    if (previousProjectIdRef.current === projectId) return;
    previousProjectIdRef.current = projectId;
    currentSaveOperationRef.current = null;
    setSaving(false);
  }, [projectId]);

  useLayoutEffect(() => {
    isActiveRef.current = true;
    return () => {
      isActiveRef.current = false;
    };
  }, []);

  const handleSave = useCallback(async () => {
    if (
      !isActiveRef.current ||
      !pendingTransform?.payload ||
      pendingTransform.projectId !== currentProjectIdRef.current
    )
      return;
    const savedProjectId = pendingTransform.projectId;
    const operationToken = ++saveOperationSequenceRef.current;
    currentSaveOperationRef.current = operationToken;
    const isCurrentOperation = () =>
      isActiveRef.current &&
      currentProjectIdRef.current === savedProjectId &&
      currentSaveOperationRef.current === operationToken;

    setSaving(true);
    clearError();
    try {
      await transformProject(savedProjectId, pendingTransform.payload, { preview: false });
      if (!isCurrentOperation()) return;

      confirmPreview();
      await refreshProject(savedProjectId, 1, pageSize);
      if (!isCurrentOperation()) return;

      markDataChanged();
      // Persisting the transform adds a log entry.
      refreshLogs();
      onClose();
    } catch (err) {
      if (isCurrentOperation()) handleError(err);
    } finally {
      if (isActiveRef.current && currentSaveOperationRef.current === operationToken) {
        currentSaveOperationRef.current = null;
        setSaving(false);
      }
    }
  }, [
    pendingTransform,
    isActiveRef,
    currentProjectIdRef,
    saveOperationSequenceRef,
    currentSaveOperationRef,
    clearError,
    confirmPreview,
    refreshProject,
    markDataChanged,
    pageSize,
    onClose,
    handleError,
    refreshLogs,
  ]);

  return { saving, handleSave };
};

export default usePreviewSave;
