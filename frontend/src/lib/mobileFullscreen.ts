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

// A altura visual pode mudar novamente depois de fullscreen e da rotação.
export function observeMobileViewport(area: HTMLElement, win: Window): () => void {
  let frame = 0;
  let timer = 0;
  const update = () => {
    const height = win.visualViewport?.height || win.innerHeight;
    if (height > 0) area.style.setProperty('--play-viewport-height', `${height}px`);
  };
  const schedule = () => {
    update();
    win.cancelAnimationFrame(frame);
    frame = win.requestAnimationFrame(update);
    win.clearTimeout(timer);
    timer = win.setTimeout(update, 350);
  };
  win.addEventListener('resize', schedule);
  win.addEventListener('orientationchange', schedule);
  win.document.addEventListener('fullscreenchange', schedule);
  win.visualViewport?.addEventListener('resize', schedule);
  schedule();
  return () => {
    win.removeEventListener('resize', schedule);
    win.removeEventListener('orientationchange', schedule);
    win.document.removeEventListener('fullscreenchange', schedule);
    win.visualViewport?.removeEventListener('resize', schedule);
    win.cancelAnimationFrame(frame);
    win.clearTimeout(timer);
    area.style.removeProperty('--play-viewport-height');
  };
}
