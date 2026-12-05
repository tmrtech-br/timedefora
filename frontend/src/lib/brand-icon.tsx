/** SVG da marca (cartucho timedefora) para geração de ícones PNG via ImageResponse. */
export function renderBrandIcon(size: number, { rounded = true }: { rounded?: boolean } = {}) {
  return (
    <div
      style={{
        width: '100%',
        height: '100%',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: rounded ? 'transparent' : '#0b0918',
      }}
    >
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width={size} height={size}>
        <rect width={48} height={48} rx={rounded ? 10 : 0} fill="#0b0918" />
        <path
          d="M14 6h20a3 3 0 0 1 3 3v25h-3v6H14v-6h-3V9a3 3 0 0 1 3-3Z"
          fill="none"
          stroke="#d75bff"
          strokeWidth={2.6}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        <path
          d="M16 11h16"
          fill="none"
          stroke="#d75bff"
          strokeWidth={1.8}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        <rect
          x={15}
          y={16}
          width={18}
          height={13}
          rx={1.5}
          fill="none"
          stroke="#d75bff"
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        <path
          d="M19.5 20.5v4M17.5 22.5h4"
          fill="none"
          stroke="#d75bff"
          strokeWidth={1.8}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        <circle cx={27} cy={21.5} r={1} fill="#d75bff" />
        <circle cx={29.5} cy={24} r={1} fill="#d75bff" />
      </svg>
    </div>
  );
}
