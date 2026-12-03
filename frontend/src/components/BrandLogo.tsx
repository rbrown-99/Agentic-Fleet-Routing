import { useState } from 'react';

interface Props {
  height?: number;
  variant?: 'full' | 'mark';
  onDark?: boolean;
}

const ACME_FULL_SRC = '/acme-logo.svg';
const ACME_MARK_SRC = '/acme-mark.svg';

export default function BrandLogo({ height = 40, variant = 'full', onDark = false }: Props) {
  const [failed, setFailed] = useState(false);

  if (!failed) {
    return (
      <img
        src={variant === 'mark' ? ACME_MARK_SRC : ACME_FULL_SRC}
        alt="Acme Logistics"
        height={height}
        style={{
          height,
          width: variant === 'mark' ? height : 'auto',
          display: 'block',
          ...(onDark ? { filter: 'brightness(0) invert(1)' } : {}),
        }}
        onError={() => setFailed(true)}
      />
    );
  }

  const blue = onDark ? '#FFFFFF' : '#005A9C';
  const inner = onDark ? '#005A9C' : '#FFFFFF';
  return (
    <svg width={height} height={height} viewBox="0 0 64 64" aria-hidden style={{ flexShrink: 0 }}>
      <rect x="4" y="4" width="56" height="56" rx="14" fill={blue} />
      <path d="M32 14 L50 52 H43 L39.4 43 H24.6 L21 52 H14 L32 14 Z M27.2 37.5 H36.8 L32 26 Z" fill={inner} />
    </svg>
  );
}
