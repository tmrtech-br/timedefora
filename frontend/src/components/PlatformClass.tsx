'use client';
import { useEffect } from 'react';

/**
 * Marca o <html> com `is-android` em navegadores Android. Os ajustes de alvo de toque (44 px) do card 400
 * valem só para essa classe, para não mexer no layout do iPhone nem do desktop, que já estão aprovados.
 */
export default function PlatformClass() {
  useEffect(() => {
    try {
      if (/Android/i.test(navigator.userAgent)) document.documentElement.classList.add('is-android');
    } catch { /* sem navigator */ }
  }, []);
  return null;
}
