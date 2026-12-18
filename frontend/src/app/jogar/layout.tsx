import type { Viewport } from 'next';

export const viewport: Viewport = {
  themeColor: '#101015',
  width: 'device-width',
  initialScale: 1,
  maximumScale: 1,
  userScalable: false,
  viewportFit: 'cover',
  interactiveWidget: 'resizes-content',
};

export default function PlayLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return children;
}
