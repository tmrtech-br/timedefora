'use client';

import { useCallback, useEffect, useRef, type HTMLAttributes, type PointerEvent, type ReactNode } from 'react';
import { computeTilt, DEFAULT_MAX_TILT_DEG } from '@/lib/tiltMath';
import styles from './TiltSpotlight.module.css';

export interface UseTiltSpotlightOptions {
  maxTilt?: number;
  disabled?: boolean;
}

function canApplyTilt(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return (
    window.matchMedia('(hover: hover) and (pointer: fine)').matches &&
    !window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

/**
 * Hook reutilizavel para aplicar inclinacao 3D leve e cursor spotlight via rAF.
 * Mantem apenas um listener de ponteiro por card e cancela o rAF no unmount.
 */
export function useTiltSpotlight(options: UseTiltSpotlightOptions = {}) {
  const { maxTilt = DEFAULT_MAX_TILT_DEG, disabled = false } = options;
  const elementRef = useRef<HTMLElement | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const pointRef = useRef<{ x: number; y: number } | null>(null);

  const setRef = useCallback((node: HTMLElement | null) => {
    elementRef.current = node;
  }, []);

  const cancelFrame = useCallback(() => {
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  }, []);

  const resetTilt = useCallback(() => {
    cancelFrame();
    pointRef.current = null;
    const el = elementRef.current;
    if (!el) return;
    el.style.setProperty('--tilt-rx', '0deg');
    el.style.setProperty('--tilt-ry', '0deg');
    delete el.dataset.tilting;
  }, [cancelFrame]);

  useEffect(() => {
    return () => {
      cancelFrame();
    };
  }, [cancelFrame]);

  useEffect(() => {
    if (disabled) {
      resetTilt();
    }
  }, [disabled, resetTilt]);

  const onPointerMove = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      if (disabled || event.pointerType === 'touch' || !canApplyTilt()) {
        return;
      }
      pointRef.current = { x: event.clientX, y: event.clientY };
      if (rafIdRef.current !== null) {
        return;
      }
      rafIdRef.current = requestAnimationFrame(() => {
        rafIdRef.current = null;
        const el = elementRef.current;
        const point = pointRef.current;
        if (!el || !point) return;

        const rect = el.getBoundingClientRect();
        const { rotateX, rotateY, mx, my } = computeTilt(point.x, point.y, rect, maxTilt);
        el.style.setProperty('--tilt-rx', `${rotateX.toFixed(2)}deg`);
        el.style.setProperty('--tilt-ry', `${rotateY.toFixed(2)}deg`);
        el.style.setProperty('--mx', `${mx.toFixed(2)}%`);
        el.style.setProperty('--my', `${my.toFixed(2)}%`);
        el.dataset.tilting = 'true';
      });
    },
    [disabled, maxTilt],
  );

  const onPointerLeave = useCallback(() => {
    resetTilt();
  }, [resetTilt]);

  return {
    ref: setRef,
    className: styles.tiltCard,
    onPointerMove,
    onPointerLeave,
  };
}

export interface TiltSpotlightProps extends Omit<HTMLAttributes<HTMLElement>, 'onPointerMove' | 'onPointerLeave'> {
  as?: 'div' | 'article' | 'section' | 'li';
  maxTilt?: number;
  disabled?: boolean;
  children: ReactNode;
  onPointerMove?: (event: PointerEvent<HTMLElement>) => void;
  onPointerLeave?: (event: PointerEvent<HTMLElement>) => void;
}

export default function TiltSpotlight({
  as: Tag = 'div',
  className,
  maxTilt,
  disabled,
  children,
  onPointerMove,
  onPointerLeave,
  ...rest
}: TiltSpotlightProps) {
  const tilt = useTiltSpotlight({ maxTilt, disabled });
  const mergedClassName = className ? `${className} ${tilt.className}` : tilt.className;

  return (
    <Tag
      {...rest}
      ref={tilt.ref}
      className={mergedClassName}
      onPointerMove={(event) => {
        tilt.onPointerMove(event);
        onPointerMove?.(event);
      }}
      onPointerLeave={(event) => {
        tilt.onPointerLeave();
        onPointerLeave?.(event);
      }}
    >
      {children}
    </Tag>
  );
}
