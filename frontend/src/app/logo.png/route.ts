import { ImageResponse } from 'next/og';
import { renderBrandIcon } from '@/lib/brand-icon';

/** Rota PNG estável (192x192) para o logo da Organization no JSON-LD. */
export function GET() {
  return new ImageResponse(renderBrandIcon(192), {
    width: 192,
    height: 192,
    headers: {
      'Cache-Control': 'public, max-age=86400, stale-while-revalidate=604800',
    },
  });
}
