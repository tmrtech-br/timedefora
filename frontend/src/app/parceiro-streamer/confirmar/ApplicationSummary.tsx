'use client';
import { Link2, UserRound } from 'lucide-react';
import { detectChannelPlatform, type ChannelPlatformKey } from '@/lib/streamerApplication';
import styles from './confirm.module.css';

export type ConfirmPreview = { name: string; channel_url: string; confirmed: boolean };

function PlatformIcon({ platform }: { platform: ChannelPlatformKey }) {
  const common = {
    width: 18,
    height: 18,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true as const,
  };
  if (platform === 'twitch') {
    return (
      <svg {...common}>
        <path d="M5 3h16v11l-4 4h-4l-3 3v-3H5V3Z" />
        <path d="M11 8v4" />
        <path d="M16 8v4" />
      </svg>
    );
  }
  if (platform === 'youtube') {
    return (
      <svg {...common}>
        <rect x="2.5" y="5.5" width="19" height="13" rx="3.5" />
        <path d="m10 9.5 5 2.5-5 2.5v-5Z" fill="currentColor" stroke="none" />
      </svg>
    );
  }
  if (platform === 'kick') {
    return (
      <svg {...common}>
        <rect x="3" y="3" width="18" height="18" rx="4" />
        <path d="M9 7.5v9" />
        <path d="m15.5 7.5-5 4.5 5 4.5" />
      </svg>
    );
  }
  if (platform === 'tiktok') {
    return (
      <svg {...common}>
        <path d="M14 4v10.5a3.5 3.5 0 1 1-2.5-3.35" />
        <path d="M14 4c.8 2.5 2.6 4 5 4" />
      </svg>
    );
  }
  if (platform === 'instagram') {
    return (
      <svg {...common}>
        <rect x="3" y="3" width="18" height="18" rx="5" />
        <circle cx="12" cy="12" r="4" />
        <circle cx="17.5" cy="6.5" r="1" fill="currentColor" stroke="none" />
      </svg>
    );
  }
  return <Link2 size={18} aria-hidden />;
}

/**
 * Lista semântica válida em HTML: cada `div` filho de `<dl>` contém apenas `<dt>` e `<dd>` diretamente.
 * O ícone decorativo fica dentro do `<dt>` com `aria-hidden="true"` e é posicionado à esquerda por CSS.
 */
export function ApplicationSummary({ preview }: { preview: ConfirmPreview }) {
  const platform = detectChannelPlatform(preview.channel_url);
  return (
    <dl className={styles.details} aria-label="Dados da candidatura">
      <div className={styles.detailRow}>
        <dt className={styles.detailTerm}>
          <span className={styles.detailIcon} aria-hidden="true">
            <UserRound size={18} />
          </span>
          <span className={styles.detailLabel}>Nome</span>
        </dt>
        <dd className={styles.detailValue}>{preview.name}</dd>
      </div>
      <div className={styles.detailRow}>
        <dt className={styles.detailTerm}>
          <span className={`${styles.detailIcon} ${styles[`platform_${platform.key}`]}`} aria-hidden="true">
            <PlatformIcon platform={platform.key} />
          </span>
          <span className={styles.detailLabel}>Link do canal</span>
          {platform.label && <span className={styles.platformTag}>{platform.label}</span>}
        </dt>
        <dd className={`${styles.detailValue} ${styles.detailUrl}`}>{preview.channel_url}</dd>
      </div>
    </dl>
  );
}
