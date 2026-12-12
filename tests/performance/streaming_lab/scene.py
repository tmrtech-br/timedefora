"""Deterministic intense-motion synthetic scenes with embedded visual frame-id barcode (Card #273)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import numpy as np

# Visual tag layout (macroblock-aligned on Y plane, top-left strip)
TAG_ORIGIN_X = 8
TAG_ORIGIN_Y = 8
TAG_CELL_W = 8
TAG_CELL_H = 16
TAG_SYNC_BITS = 2          # [WHITE=235, BLACK=16] calibration cells
TAG_FRAME_ID_BITS = 16     # 0..65535 frame_id
TAG_SESSION_BITS = 4       # 0..15 session slot
TAG_CRC_BITS = 8           # CRC-8/SMBUS over (frame_id, session_slot)
TAG_TOTAL_CELLS = TAG_SYNC_BITS + TAG_FRAME_ID_BITS + TAG_SESSION_BITS + TAG_CRC_BITS  # 30 cells = 240 px
TAG_BAND_HEIGHT = 32       # y < 32 holds the barcode strip; scene ROI starts at y >= 32

LUMA_BLACK = 16
LUMA_WHITE = 235
MIN_SYNC_CONTRAST = 40.0


def crc8_smbus(data: bytes) -> int:
    """Deterministic CRC-8 (poly 0x07) to reject misdecoded or corrupted visual tags."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


def pack_tag_bits(frame_id: int, session_slot: int = 0) -> list[int]:
    """Pack (frame_id, session_slot, crc8) into 28 payload bits (MSB first)."""
    fid = int(frame_id) & 0xFFFF
    slot = int(session_slot) & 0x0F
    raw = bytes([(fid >> 8) & 0xFF, fid & 0xFF, slot])
    crc = crc8_smbus(raw)
    bits: list[int] = []
    for shift in range(TAG_FRAME_ID_BITS - 1, -1, -1):
        bits.append((fid >> shift) & 1)
    for shift in range(TAG_SESSION_BITS - 1, -1, -1):
        bits.append((slot >> shift) & 1)
    for shift in range(TAG_CRC_BITS - 1, -1, -1):
        bits.append((crc >> shift) & 1)
    return bits


def stamp_visual_tag(y_plane: np.ndarray, frame_id: int, session_slot: int = 0) -> None:
    """Stamp high-contrast macroblock-aligned luma barcode onto the top-left strip of y_plane in-place."""
    h, w = y_plane.shape
    min_w = TAG_ORIGIN_X + TAG_TOTAL_CELLS * TAG_CELL_W + 8
    if h < TAG_BAND_HEIGHT or w < min_w:
        raise ValueError(
            f"Resolução {w}x{h} insuficiente para tag visual (mínimo {min_w}x{TAG_BAND_HEIGHT})."
        )
    # Dark quiet border around the barcode strip for reliable thresholding after H.264 compression
    y_plane[0:TAG_BAND_HEIGHT, 0:min_w] = LUMA_BLACK

    bits = pack_tag_bits(frame_id, session_slot)
    cells = [1, 0] + bits  # Calibration: cell 0 = WHITE, cell 1 = BLACK
    y0 = TAG_ORIGIN_Y
    y1 = TAG_ORIGIN_Y + TAG_CELL_H
    for idx, bit in enumerate(cells):
        x0 = TAG_ORIGIN_X + idx * TAG_CELL_W
        x1 = x0 + TAG_CELL_W
        y_plane[y0:y1, x0:x1] = LUMA_WHITE if bit else LUMA_BLACK


@dataclass(frozen=True)
class DecodedTag:
    frame_id: int
    session_slot: int
    sync_contrast: float
    crc_valid: bool


def decode_visual_tag(y_plane: np.ndarray) -> DecodedTag | None:
    """Decode embedded visual frame_id and session_slot from a decoded Y plane.

    Returns None if calibration contrast is too low or CRC-8 fails (fail-closed alignment).
    """
    h, w = y_plane.shape
    min_w = TAG_ORIGIN_X + TAG_TOTAL_CELLS * TAG_CELL_W + 8
    if h < TAG_BAND_HEIGHT or w < min_w:
        return None

    # Sample inner core of each cell (margin 2px x, 4px y) to avoid H.264 block-edge ringing
    y0 = TAG_ORIGIN_Y + 4
    y1 = TAG_ORIGIN_Y + TAG_CELL_H - 4
    means = np.empty(TAG_TOTAL_CELLS, dtype=np.float32)
    for idx in range(TAG_TOTAL_CELLS):
        x0 = TAG_ORIGIN_X + idx * TAG_CELL_W + 2
        x1 = TAG_ORIGIN_X + (idx + 1) * TAG_CELL_W - 2
        means[idx] = float(y_plane[y0:y1, x0:x1].mean())

    white_val = float(means[0])
    black_val = float(means[1])
    contrast = white_val - black_val
    if contrast < MIN_SYNC_CONTRAST:
        return None

    threshold = 0.5 * (white_val + black_val)
    bits = [1 if float(means[2 + i]) >= threshold else 0 for i in range(TAG_TOTAL_CELLS - TAG_SYNC_BITS)]

    fid = 0
    for b in bits[:TAG_FRAME_ID_BITS]:
        fid = (fid << 1) | b
    slot = 0
    for b in bits[TAG_FRAME_ID_BITS : TAG_FRAME_ID_BITS + TAG_SESSION_BITS]:
        slot = (slot << 1) | b
    rx_crc = 0
    for b in bits[TAG_FRAME_ID_BITS + TAG_SESSION_BITS :]:
        rx_crc = (rx_crc << 1) | b

    expected_crc = crc8_smbus(bytes([(fid >> 8) & 0xFF, fid & 0xFF, slot]))
    if rx_crc != expected_crc:
        return None
    return DecodedTag(frame_id=fid, session_slot=slot, sync_contrast=round(contrast, 2), crc_valid=True)


@dataclass(frozen=True)
class SourceSceneStats:
    """Verifiable source scene baseline metrics (distinguished from pipeline degradation)."""

    profile_name: str
    seed: int
    width: int
    height: int
    pool_size: int
    luma_mean: float
    luma_std: float
    temporal_mad_mean: float
    temporal_mad_max: float
    scene_cut_indices: list[int]
    generation_time_s: float
    pool_ram_mb: float
    source_identity_psnr_db: float  # Ideal reference self-check (100.0 dB cap for lossless identity)
    source_identity_ssim: float     # Ideal reference self-check (1.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_name": self.profile_name,
            "seed": self.seed,
            "width": self.width,
            "height": self.height,
            "pool_size": self.pool_size,
            "luma_mean": self.luma_mean,
            "luma_std": self.luma_std,
            "temporal_mad_mean": self.temporal_mad_mean,
            "temporal_mad_max": self.temporal_mad_max,
            "scene_cut_indices": list(self.scene_cut_indices),
            "generation_time_s": self.generation_time_s,
            "pool_ram_mb": self.pool_ram_mb,
            "source_identity_psnr_db": self.source_identity_psnr_db,
            "source_identity_ssim": self.source_identity_ssim,
        }


class StreamingSceneGenerator:
    """Deterministic high-motion YUV420p gameplay scene generator with visual frame-id stamping.

    Pre-renders a cyclic base motion pool (shared read-only across concurrent sessions to keep RAM
    bounded) and stamps a unique CRC-protected visual barcode per (frame_id, session_slot).
    Because reconstruction is deterministic, any received frame_id can be matched back to its exact
    ground-truth source Y/U/V planes without caching thousands of frames in RAM.
    """

    def __init__(
        self,
        width: int = 1280,
        height: int = 720,
        pool_size: int = 90,
        seed: int = 273,
    ) -> None:
        if width <= 0 or height <= 0 or width % 2 != 0 or height % 2 != 0:
            raise ValueError(f"Resolução deve ser par e positiva: {width}x{height}")
        min_w = TAG_ORIGIN_X + TAG_TOTAL_CELLS * TAG_CELL_W + 8
        if width < min_w or height < 64:
            raise ValueError(f"Resolução mínima suportada pelo lab é {min_w}x64, recebido {width}x{height}")
        if pool_size < 4:
            raise ValueError(f"pool_size deve ser >= 4, recebido {pool_size}")

        self.width = width
        self.height = height
        self.pool_size = pool_size
        self.seed = seed

        t0 = time.perf_counter()
        rng = np.random.default_rng(seed)
        self._y_pool: list[np.ndarray] = []
        self._u_pool: list[np.ndarray] = []
        self._v_pool: list[np.ndarray] = []

        # Base high-frequency spatial texture tiled with fast pan/scroll every frame
        tex_h = height + 128
        tex_w = width + 128
        yy = np.linspace(0.0, 12.0 * np.pi, tex_h, dtype=np.float32)[:, None]
        xx = np.linspace(0.0, 16.0 * np.pi, tex_w, dtype=np.float32)[None, :]
        # Coarse + structured procedural game texture (terrain, architecture, foliage blocks — realistic for H.264)
        coarse = 42.0 * np.sin(xx * 0.55 + yy * 0.35) + 28.0 * np.cos(xx * 1.3 - yy * 0.9)
        block_noise = rng.integers(-12, 13, size=((tex_h + 7) // 8, (tex_w + 7) // 8), dtype=np.int16)
        fine = np.repeat(np.repeat(block_noise, 8, axis=0), 8, axis=1)[:tex_h, :tex_w].astype(np.float32)
        base_luma = np.clip(118.0 + coarse + fine, 24.0, 232.0).astype(np.uint8)

        # Second biome texture for sharp scene cuts (stresses IDR / bitrate spikes)
        biome2 = np.clip(
            128.0 + 48.0 * np.sin(xx * 1.1 - yy * 1.4) + 24.0 * np.cos(xx * 2.2 + yy * 0.5) - fine * 0.85,
            24.0,
            232.0,
        ).astype(np.uint8)

        cw, ch = width // 2, height // 2
        u_base_x = np.linspace(0.0, 6.0 * np.pi, cw, dtype=np.float32)[None, :]
        v_base_y = np.linspace(0.0, 4.0 * np.pi, ch, dtype=np.float32)[:, None]

        # Moving high-contrast sprites (simulating fast gameplay action / camera motion)
        num_sprites = 10
        sprite_x0 = rng.integers(32, max(33, width - 96), size=num_sprites)
        sprite_y0 = rng.integers(TAG_BAND_HEIGHT + 16, max(TAG_BAND_HEIGHT + 17, height - 96), size=num_sprites)
        sprite_vx = rng.choice([-19, -15, -11, 11, 15, 19], size=num_sprites)
        sprite_vy = rng.choice([-13, -9, -7, 7, 9, 13], size=num_sprites)
        sprite_sz = rng.integers(24, 68, size=num_sprites)
        sprite_val = rng.choice([28, 224, 240, 44], size=num_sprites)

        scene_cuts: list[int] = []
        cut_period = max(15, pool_size // 3)
        luma_means: list[float] = []
        luma_stds: list[float] = []
        temporal_mads: list[float] = []
        prev_y: np.ndarray | None = None

        for idx in range(pool_size):
            biome_phase = (idx // cut_period) % 2
            if idx > 0 and idx % cut_period == 0:
                scene_cuts.append(idx)
            src_tex = base_luma if biome_phase == 0 else biome2

            # Fast camera pan across base texture
            ox = (idx * 17) % 128
            oy = (idx * 11) % 128
            y = src_tex[oy : oy + height, ox : ox + width].copy()

            # Smooth parallax grid lines (2px thick to avoid 1px aliasing ringing while keeping motion cues)
            stripe_offset = (idx * 14) % 64
            for row in range(TAG_BAND_HEIGHT, height - 1, 48):
                y[row : row + 2, :] = np.clip(y[row : row + 2, :].astype(np.int16) + 22, 16, 235).astype(np.uint8)
            for col in range(stripe_offset, width - 1, 64):
                y[:, col : col + 2] = np.clip(y[:, col : col + 2].astype(np.int16) - 20, 16, 235).astype(np.uint8)

            # Fast moving sprites + sharp inner contrast crosshairs
            usable_h = max(16, height - TAG_BAND_HEIGHT - 16)
            for s in range(num_sprites):
                sw = int(sprite_sz[s])
                sh = max(16, int(sw * 0.75))
                sx = int((sprite_x0[s] + idx * sprite_vx[s]) % max(1, width - sw))
                sy = TAG_BAND_HEIGHT + 8 + int((sprite_y0[s] - TAG_BAND_HEIGHT + idx * sprite_vy[s]) % max(1, usable_h - sh))
                sy_end = min(height, sy + sh)
                sx_end = min(width, sx + sw)
                y[sy:sy_end, sx:sx_end] = int(sprite_val[s])
                # Inner contrasting emblem inside each sprite for sharp edges
                if sy_end - sy > 8 and sx_end - sx > 8:
                    inv_v = 232 if sprite_val[s] < 128 else 24
                    y[sy + 4 : sy_end - 4, sx + 4 : sx_end - 4] = inv_v

            # Animated HUD bottom bar (mimics health/minimap/score changes)
            hud_h = max(12, height // 24)
            hud_y0 = height - hud_h - 8
            bar_w = int(((idx % 30) + 1) / 30.0 * (width // 3))
            y[hud_y0 : hud_y0 + hud_h, 16 : 16 + width // 3] = 32
            y[hud_y0 + 2 : hud_y0 + hud_h - 2, 18 : 18 + bar_w] = 228

            # Chroma planes with moving color gradients (realistic YUV420p workload)
            phase = idx * 0.22
            u = np.clip(
                128.0 + 36.0 * np.sin(u_base_x + phase) + (18.0 if biome_phase else -18.0),
                32.0,
                224.0,
            ).astype(np.uint8)
            u = np.broadcast_to(u, (ch, cw)).copy()
            v = np.clip(
                128.0 + 36.0 * np.cos(v_base_y - phase * 0.85) + (-16.0 if biome_phase else 16.0),
                32.0,
                224.0,
            ).astype(np.uint8)
            v = np.broadcast_to(v, (ch, cw)).copy()

            roi = y[TAG_BAND_HEIGHT:, :]
            luma_means.append(float(roi.mean()))
            luma_stds.append(float(roi.std()))
            if prev_y is not None:
                mad = float(np.abs(roi.astype(np.int16) - prev_y.astype(np.int16)).mean())
                temporal_mads.append(mad)
            prev_y = roi

            self._y_pool.append(y)
            self._u_pool.append(u)
            self._v_pool.append(v)

        gen_s = time.perf_counter() - t0
        bytes_total = sum(a.nbytes for a in self._y_pool) + sum(a.nbytes for a in self._u_pool) + sum(a.nbytes for a in self._v_pool)
        self.stats = SourceSceneStats(
            profile_name=f"intense_gameplay_{width}x{height}",
            seed=seed,
            width=width,
            height=height,
            pool_size=pool_size,
            luma_mean=round(float(np.mean(luma_means)), 2),
            luma_std=round(float(np.mean(luma_stds)), 2),
            temporal_mad_mean=round(float(np.mean(temporal_mads)) if temporal_mads else 0.0, 2),
            temporal_mad_max=round(float(np.max(temporal_mads)) if temporal_mads else 0.0, 2),
            scene_cut_indices=scene_cuts,
            generation_time_s=round(gen_s, 3),
            pool_ram_mb=round(bytes_total / (1024 * 1024), 2),
            source_identity_psnr_db=100.0,
            source_identity_ssim=1.0,
        )

    def get_reference_planes(self, frame_id: int, session_slot: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Reconstruct exact (Y, U, V) planes for (frame_id, session_slot) with visual barcode stamped."""
        pool_idx = int(frame_id) % self.pool_size
        y = self._y_pool[pool_idx].copy()
        stamp_visual_tag(y, frame_id=frame_id, session_slot=session_slot)
        return y, self._u_pool[pool_idx], self._v_pool[pool_idx]

    def build_av_frame(self, frame_id: int, session_slot: int = 0) -> Any:
        """Build a real PyAV yuv420p VideoFrame with embedded visual frame_id tag."""
        import av

        y, u, v = self.get_reference_planes(frame_id, session_slot=session_slot)
        frame = av.VideoFrame(self.width, self.height, "yuv420p")
        frame.planes[0].update(y)
        frame.planes[1].update(u)
        frame.planes[2].update(v)
        return frame


def extract_tag_band_y(frame: Any) -> np.ndarray:
    """Fast hot-path extraction of only the top TAG_BAND_HEIGHT rows of Y plane (minimal memory copy)."""
    if frame.format.name != "yuv420p":
        frame = frame.reformat(format="yuv420p")
    plane = frame.planes[0]
    line_size = plane.line_size
    rows = min(TAG_BAND_HEIGHT, frame.height)
    w = frame.width
    arr = np.frombuffer(plane, dtype=np.uint8, count=rows * line_size)
    return arr.reshape((rows, line_size))[:, :w]


def extract_y_plane(frame: Any) -> np.ndarray:
    """Extract contiguous 2D uint8 Y plane from a PyAV VideoFrame (converting to yuv420p if needed)."""
    if frame.format.name != "yuv420p":
        frame = frame.reformat(format="yuv420p")
    plane = frame.planes[0]
    arr = np.frombuffer(plane, dtype=np.uint8)
    line_size = plane.line_size
    h = frame.height
    w = frame.width
    return arr[: h * line_size].reshape((h, line_size))[:, :w].copy()


def extract_yuv420p_planes(frame: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Extract contiguous (Y, U, V) 2D uint8 planes from a PyAV VideoFrame."""
    if frame.format.name != "yuv420p":
        frame = frame.reformat(format="yuv420p")
    w, h = frame.width, frame.height
    cw, ch = w // 2, h // 2

    def _plane(p: Any, rows: int, cols: int) -> np.ndarray:
        raw = np.frombuffer(p, dtype=np.uint8)
        return raw[: rows * p.line_size].reshape((rows, p.line_size))[:, :cols].copy()

    return (
        _plane(frame.planes[0], h, w),
        _plane(frame.planes[1], ch, cw),
        _plane(frame.planes[2], ch, cw),
    )
