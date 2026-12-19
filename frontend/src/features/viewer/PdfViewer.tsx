import { useEffect, useRef, useState } from "react";
import { PdfViewerSkeleton } from "../../components/ui/Skeleton";
import { useViewerStore } from "../../hooks/useViewerStore";
import { authFetch } from "../../lib/apiClient";
import { useAuthStore } from "../../lib/auth";
import { HighlightLayer } from "./HighlightLayer";
import { ViewerToolbar } from "./ViewerToolbar";

export function PdfViewer() {
  const { open, documentId, filename, targetPage, targetBBoxes, closeViewer } = useViewerStore();

  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [currentPage, setCurrentPage] = useState(targetPage || 1);
  const [totalPages, setTotalPages] = useState(1);
  const [zoom, setZoom] = useState(1.0);

  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (targetPage) {
      setCurrentPage(targetPage);
    }
  }, [targetPage]);

  const currentWorkspace = useAuthStore((s) => s.currentWorkspace);

  useEffect(() => {
    let active = true;
    let createdUrl: string | null = null;
    const wsId = currentWorkspace?.id;
    setBlobUrl(null);
    if (!open || !documentId || !wsId) {
      return;
    }

    const loadPdf = async () => {
      setLoading(true);
      try {
        const res = await authFetch(`/workspaces/${wsId}/documents/${documentId}/file`);
        if (!res.ok) throw new Error("Failed to load PDF file");
        const blob = await res.blob();
        if (active) {
          createdUrl = URL.createObjectURL(blob);
          setBlobUrl(createdUrl);
        }
      } catch (err) {
        console.error(err);
      } finally {
        if (active) setLoading(false);
      }
    };

    loadPdf();

    return () => {
      active = false;
      // Release the previous document's blob (they were leaked on every switch)
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
    // The token is read at request time by authFetch, so a silent refresh no longer
    // re-downloads the whole PDF.
  }, [open, documentId, currentWorkspace?.id]);

  if (!open) return null;

  if (loading && !blobUrl) {
    return <PdfViewerSkeleton />;
  }

  return (
    <div className="h-full flex flex-col bg-surface-light dark:bg-bg-dark border-l border-border-light dark:border-border-dark overflow-hidden">
      <ViewerToolbar
        filename={filename}
        currentPage={currentPage}
        totalPages={totalPages}
        zoom={zoom}
        onPageChange={setCurrentPage}
        onZoomChange={setZoom}
        onClose={closeViewer}
      />

      <div
        ref={containerRef}
        className="flex-1 overflow-auto p-4 flex items-center justify-center relative bg-muted-light/10 dark:bg-black/30"
      >
        {loading && (
          <div className="flex flex-col items-center gap-2">
            <div className="w-7 h-7 rounded-full border-2 border-border-light dark:border-border-dark border-t-black dark:border-t-white animate-spin" />
            <p className="text-xs text-muted-light dark:text-muted-dark">Loading PDF...</p>
          </div>
        )}

        {blobUrl && !loading && (
          <div
            className="relative shadow-lg rounded bg-white transition-transform duration-200"
            style={{
              width: `${595 * zoom}px`,
              minHeight: `${842 * zoom}px`,
            }}
          >
            {/* Embedded PDF page view */}
            <iframe
              src={`${blobUrl}#page=${currentPage}&toolbar=0&navpanes=0`}
              className="w-full h-full min-h-[750px] rounded border-0"
              title="PDF Viewer"
              onLoad={() => setTotalPages((p) => Math.max(p, currentPage))}
            />

            {/* Overlaid Highlight Layer on Target Page */}
            {currentPage === targetPage && targetBBoxes && targetBBoxes.length > 0 && (
              <HighlightLayer
                bboxes={targetBBoxes.filter((b) => b.page === currentPage)}
                scale={zoom}
                pageWidth={595}
                pageHeight={842}
              />
            )}
          </div>
        )}
      </div>
    </div>
  );
}
