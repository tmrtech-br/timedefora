export function observeMobileFullscreen(
  doc: Document,
  viewport: VisualViewport | null,
  setMobileFull: (value: boolean) => void,
): () => void {
  let nativeActive = Boolean(doc.fullscreenElement);
  const sync = () => {
    const active = Boolean(doc.fullscreenElement);
    if (active !== nativeActive) {
      nativeActive = active;
      setMobileFull(active);
    }
  };
  doc.addEventListener('fullscreenchange', sync);
  viewport?.addEventListener('resize', sync);
  return () => {
    doc.removeEventListener('fullscreenchange', sync);
    viewport?.removeEventListener('resize', sync);
  };
}
