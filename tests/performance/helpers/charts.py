"""Pure-Python SVG chart generator for performance reports (zero external deps)."""
from __future__ import annotations

from pathlib import Path
from typing import Sequence


def write_bar_line_svg(
    out_path: Path,
    title: str,
    labels: Sequence[str],
    series: dict[str, Sequence[float]],
    y_label: str = "ms",
) -> None:
    """Render a clean multi-series SVG line chart."""
    w, h = 820, 400
    pad_l, pad_r, pad_t, pad_b = 70, 30, 50, 70
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    all_vals = [v for vals in series.values() for v in vals]
    max_y = max(all_vals) if all_vals and max(all_vals) > 0 else 1.0
    max_y *= 1.12

    colors = ["#2563eb", "#dc2626", "#16a34a", "#d97706", "#7c3aed"]
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" style="background:#0f172a;font-family:system-ui,sans-serif">',
        f'<text x="{w/2}" y="28" fill="#f8fafc" font-size="16" font-weight="bold" text-anchor="middle">{title}</text>',
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t+plot_h}" stroke="#475569" stroke-width="1"/>',
        f'<line x1="{pad_l}" y1="{pad_t+plot_h}" x2="{pad_l+plot_w}" y2="{pad_t+plot_h}" stroke="#475569" stroke-width="1"/>',
        f'<text x="18" y="{pad_t+plot_h/2}" fill="#94a3b8" font-size="12" text-anchor="middle" transform="rotate(-90 18 {pad_t+plot_h/2})">{y_label}</text>',
    ]

    for i in range(5):
        frac = i / 4.0
        y = pad_t + plot_h - frac * plot_h
        val = round(max_y * frac, 1)
        lines.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l+plot_w}" y2="{y:.1f}" stroke="#1e293b" stroke-width="1"/>')
        lines.append(f'<text x="{pad_l-8}" y="{y+4:.1f}" fill="#94a3b8" font-size="11" text-anchor="end">{val}</text>')

    n = len(labels)
    for idx, lbl in enumerate(labels):
        x = pad_l + (idx / max(n - 1, 1)) * plot_w if n > 1 else pad_l + plot_w / 2
        lines.append(f'<text x="{x:.1f}" y="{pad_t+plot_h+20}" fill="#cbd5e1" font-size="11" text-anchor="middle">{lbl}</text>')

    for s_idx, (name, vals) in enumerate(series.items()):
        color = colors[s_idx % len(colors)]
        pts = []
        for idx, v in enumerate(vals):
            x = pad_l + (idx / max(n - 1, 1)) * plot_w if n > 1 else pad_l + plot_w / 2
            y = pad_t + plot_h - (v / max_y) * plot_h
            pts.append((x, y, v))
        if len(pts) > 1:
            poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts)
            lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{poly}"/>')
        for x, y, v in pts:
            lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{color}"/>')
            lines.append(f'<text x="{x:.1f}" y="{y-8:.1f}" fill="{color}" font-size="10" text-anchor="middle">{v}</text>')

        lx = pad_l + s_idx * 150
        ly = h - 18
        lines.append(f'<rect x="{lx}" y="{ly-10}" width="12" height="12" fill="{color}" rx="2"/>')
        lines.append(f'<text x="{lx+18}" y="{ly}" fill="#e2e8f0" font-size="12">{name}</text>')

    lines.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
