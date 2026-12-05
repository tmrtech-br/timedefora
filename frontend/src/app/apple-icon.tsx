import { ImageResponse } from 'next/og';
import { renderBrandIcon } from '@/lib/brand-icon';

export const size = { width: 180, height: 180 };
export const contentType = 'image/png';

export default function AppleIcon() {
  return new ImageResponse(renderBrandIcon(180, { rounded: false }), { ...size });
}
