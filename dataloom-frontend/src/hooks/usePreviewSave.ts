import { useState, useCallback, useEffect, useRef } from "react";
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
  const {
    projectId,
    confirmPreview,
    refreshProject,
    markDataChanged,
    pageSize,
    pendingTransform,
  } = useProjectContext();
  const { refreshLogs } = useHistoryRefresh();
  const [saving, setSaving] = useState(false);
  const isActiveRef = useRef(true);
  const currentProjectIdRef = useRef(projectId);
  const currentPendingTransformRef = useRef(pendingTransform);
  currentProjectIdRef.current = projectId;
  currentPendingTransformRef.current = pendingTransform;

  useEffect(() => {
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
    setSaving(true);
    clearError();
    try {
      await transformProject(pendingTransform.projectId, pendingTransform.payload, {
        preview: false,
      });
      if (
        !isActiveRef.current ||
        currentProjectIdRef.current !== pendingTransform.projectId ||
        currentPendingTransformRef.current !== pendingTransform
      )
        return;
      await refreshProject(pendingTransform.projectId, 1, pageSize);
      if (
        !isActiveRef.current ||
        currentProjectIdRef.current !== pendingTransform.projectId ||
        currentPendingTransformRef.current !== pendingTransform
      )
        return;
      confirmPreview();
      markDataChanged();
      // Persisting the transform adds a log entry.
      refreshLogs();
      onClose();
    } catch (err) {
      if (
        isActiveRef.current &&
        currentProjectIdRef.current === pendingTransform.projectId &&
        currentPendingTransformRef.current === pendingTransform
      ) {
        handleError(err);
      }
    } finally {
      if (isActiveRef.current) {
        setSaving(false);
      }
    }
  }, [
    pendingTransform,
    isActiveRef,
    currentPendingTransformRef,
    currentProjectIdRef,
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
