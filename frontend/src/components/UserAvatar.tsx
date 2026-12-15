'use client';
import { useEffect, useRef, useState } from 'react';

export function resolveSafeAvatarUrl(src: string | null | undefined): string | null {
  if (typeof src !== 'string') return null;
  const trimmed = src.trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return null;
  if (trimmed.startsWith('/')) {
    return trimmed.startsWith('//') || trimmed.includes('\\') ? null : trimmed;
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' ? parsed.toString() : null;
  } catch {
    return null;
  }
}

export function avatarInitial(username?: string | null, fullName?: string | null): string {
  const fromUsername = (username || '').trim()[0];
  if (fromUsername) return fromUsername.toUpperCase();
  const fromFullName = (fullName || '').trim()[0];
  if (fromFullName) return fromFullName.toUpperCase();
  return '?';
}

type UserAvatarProps = {
  src: string | null | undefined;
  username: string;
  fullName?: string | null;
  className?: string;
};

/** Exibe foto de perfil com fallback acessível imediato e sem loops de retry em caso de falha. */
export default function UserAvatar({ src, username, fullName, className }: UserAvatarProps) {
  const safeSrc = resolveSafeAvatarUrl(src);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const imgRef = useRef<HTMLImageElement>(null);

  useEffect(() => {
    if (!safeSrc) return;
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth === 0) {
      setFailedSrc(safeSrc);
    }
  }, [safeSrc]);

  if (safeSrc && failedSrc !== safeSrc) {
    return (
      <img
        ref={imgRef}
        className={className}
        src={safeSrc}
        alt=""
        decoding="async"
        onError={() => setFailedSrc(safeSrc)}
      />
    );
  }

  return (
    <span className={className} aria-hidden="true" data-avatar-fallback="true">
      {avatarInitial(username, fullName)}
    </span>
  );
}
