'use client';

import { useEffect, useId, useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Maximize2, Play, X } from 'lucide-react';
import {
  formatVideoDuration,
  getCachedLinkVideoAvailable,
  LINK_VIDEO_GUIDES,
  type LinkVideoKey,
} from '@/lib/linkVideoGuides';
import styles from './LinkVideoGuide.module.css';

/**
 * Card 465: botão expansível "Ver como fazer" com player <video> MP4 inline e ampliação em diálogo nativo.
 * - Começa sempre fechado e só carrega o vídeo ao abrir.
 * - Sem autoplay com som (controles nativos sob comando do usuário).
 * - Enquanto o arquivo MP4 previsto não existir, o botão não aparece.
 */
export default function LinkVideoGuide({
  guideKey,
  hint,
}: {
  guideKey: LinkVideoKey;
  /** Nota curta opcional exibida abaixo do vídeo aberto. */
  hint?: string;
}) {
  const guide = LINK_VIDEO_GUIDES[guideKey];
  const [available, setAvailable] = useState(false);
  const [open, setOpen] = useState(false);
  const [zoomed, setZoomed] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [realDuration, setRealDuration] = useState('');

  const panelId = useId();
  const zoomTitleId = useId();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const zoomTriggerRef = useRef<HTMLButtonElement>(null);
  const zoomDialogRef = useRef<HTMLDialogElement>(null);
  const zoomCloseRef = useRef<HTMLButtonElement>(null);
  const inlineVideoRef = useRef<HTMLVideoElement>(null);
  const zoomVideoRef = useRef<HTMLVideoElement>(null);
  const resumeTimeRef = useRef(0);

  useEffect(() => {
    let cancelled = false;
    setAvailable(false);
    setOpen(false);
    setZoomed(false);
    setLoadError(false);
    setRealDuration('');
    resumeTimeRef.current = 0;

    void getCachedLinkVideoAvailable(guide.src).then((ok) => {
      if (!cancelled) setAvailable(ok);
    });
    return () => {
      cancelled = true;
    };
  }, [guide.src]);

  useEffect(() => {
    const dialog = zoomDialogRef.current;
    if (!zoomed || !dialog) return;
    if (!dialog.open) {
      dialog.showModal();
      zoomCloseRef.current?.focus();
    }
    return () => {
      if (dialog.open) dialog.close();
    };
  }, [zoomed]);

  if (!available) return null;

  const durationLabel = realDuration || guide.durationLabel;

  function syncDuration(video: HTMLVideoElement) {
    const formatted = formatVideoDuration(video.duration);
    if (formatted) setRealDuration(formatted);
  }

  function closeInline() {
    inlineVideoRef.current?.pause();
    zoomVideoRef.current?.pause();
    if (zoomDialogRef.current?.open) zoomDialogRef.current.close();
    setZoomed(false);
    setOpen(false);
    toggleRef.current?.focus();
  }

  function toggleOpen() {
    if (open) {
      closeInline();
      return;
    }
    setLoadError(false);
    setOpen(true);
  }

  function openZoom() {
    const current = inlineVideoRef.current;
    if (current) {
      resumeTimeRef.current = Number.isFinite(current.currentTime) ? current.currentTime : 0;
      current.pause();
    } else {
      resumeTimeRef.current = 0;
    }
    setZoomed(true);
  }

  function closeZoom() {
    const zoomVideo = zoomVideoRef.current;
    const inlineVideo = inlineVideoRef.current;
    if (zoomVideo) {
      const time = Number.isFinite(zoomVideo.currentTime) ? zoomVideo.currentTime : 0;
      zoomVideo.pause();
      if (inlineVideo && time > 0) {
        try {
          inlineVideo.currentTime = time;
        } catch {
          // Ignora caso o vídeo inline ainda não esteja pronto para seek.
        }
      }
    }
    if (zoomDialogRef.current?.open) zoomDialogRef.current.close();
    setZoomed(false);
    zoomTriggerRef.current?.focus();
  }

  return (
    <div className={styles.wrap} data-video-guide={guide.key}>
      <button
        ref={toggleRef}
        type="button"
        className={styles.trigger}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={toggleOpen}
      >
        <span className={styles.playBadge} aria-hidden="true">
          <Play size={16} fill="currentColor" />
        </span>
        <span className={styles.meta}>
          <span className={styles.title}>{guide.title}</span>
          <span className={styles.subtitle}>Passo a passo em vídeo · {durationLabel}</span>
        </span>
        <span className={styles.toggle}>
          <span>{open ? 'Fechar' : 'Abrir'}</span>
          {open ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
        </span>
      </button>

      {open && (
        <div id={panelId} className={styles.media} role="region" aria-label={guide.zoomTitle}>
          {loadError ? (
            <p className={styles.error} role="alert">
              Não foi possível carregar o vídeo agora. Tente novamente mais tarde.
            </p>
          ) : (
            <video
              ref={inlineVideoRef}
              className={styles.video}
              src={guide.src}
              controls
              playsInline
              preload="metadata"
              aria-label={guide.videoAriaLabel}
              onLoadedMetadata={(event) => syncDuration(event.currentTarget)}
              onError={() => setLoadError(true)}
            />
          )}
          <div className={styles.foot}>
            <p className={styles.caption}>
              {hint || 'Use os controles do vídeo para reproduzir, pausar ou avançar.'}
            </p>
            <div className={styles.actions}>
              {!loadError && (
                <button
                  ref={zoomTriggerRef}
                  type="button"
                  className="btn sm"
                  aria-label={`Ampliar vídeo: ${guide.stepLabel}`}
                  onClick={openZoom}
                >
                  <Maximize2 size={14} aria-hidden="true" /> Ampliar
                </button>
              )}
              <button
                type="button"
                className="btn sm"
                aria-label={`Fechar vídeo: ${guide.stepLabel}`}
                onClick={closeInline}
              >
                <X size={14} aria-hidden="true" /> Fechar
              </button>
            </div>
          </div>
        </div>
      )}

      {zoomed && (
        <dialog
          ref={zoomDialogRef}
          className={styles.zoomDialog}
          aria-modal="true"
          aria-labelledby={zoomTitleId}
          onCancel={(event) => {
            event.preventDefault();
            event.stopPropagation();
            closeZoom();
          }}
        >
          <div className={styles.zoomHead}>
            <h4 id={zoomTitleId} className={styles.zoomTitle}>{guide.zoomTitle}</h4>
            <button
              ref={zoomCloseRef}
              type="button"
              className="btn sm"
              onClick={closeZoom}
            >
              <X size={15} aria-hidden="true" /> Fechar vídeo
            </button>
          </div>
          <video
            ref={zoomVideoRef}
            className={styles.zoomVideo}
            src={guide.src}
            controls
            playsInline
            preload="metadata"
            aria-label={guide.zoomAriaLabel}
            onLoadedMetadata={(event) => {
              syncDuration(event.currentTarget);
              if (resumeTimeRef.current > 0) {
                try {
                  event.currentTarget.currentTime = resumeTimeRef.current;
                } catch {
                  // Ignora caso o seek inicial não seja suportado.
                }
              }
            }}
          />
        </dialog>
      )}
    </div>
  );
}
