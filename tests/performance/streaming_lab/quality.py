"""Visual quality metrics: exact NumPy Y-plane PSNR, windowed SSIM, and optional native PyAV libvmaf (Card #273)."""
from __future__ import annotations

import gc
import json
import math
import os
import tempfile
import uuid
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from streaming_lab.scene import TAG_BAND_HEIGHT

PSNR_IDENTICAL_CAP_DB = 100.0


def compute_psnr(ref_y: np.ndarray, dist_y: np.ndarray, *, crop_top: int = TAG_BAND_HEIGHT) -> float:
    """Compute Y-plane PSNR in dB (capped at 100.0 dB for identical frames).

    By default crops the top TAG_BAND_HEIGHT rows so visual barcode pixels do not skew scene PSNR.
    """
    if ref_y.shape != dist_y.shape:
        raise ValueError(f"Dimensões divergentes para PSNR: ref={ref_y.shape}, dist={dist_y.shape}")
    if crop_top > 0 and ref_y.shape[0] > crop_top:
        r = ref_y[crop_top:, :].astype(np.float64)
        d = dist_y[crop_top:, :].astype(np.float64)
    else:
        r = ref_y.astype(np.float64)
        d = dist_y.astype(np.float64)

    mse = float(np.mean((r - d) ** 2))
    if mse <= 1e-12:
        return PSNR_IDENTICAL_CAP_DB
    psnr = 10.0 * math.log10((255.0 * 255.0) / mse)
    return round(min(psnr, PSNR_IDENTICAL_CAP_DB), 4)


def _box_mean_2d(img: np.ndarray, win: int) -> np.ndarray:
    """Fast exact 2D sliding-window mean via integral image (valid region, pure NumPy, O(H*W))."""
    h, w = img.shape
    if h < win or w < win:
        return np.array([[float(img.mean())]], dtype=np.float64)
    integ = np.pad(img, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    integ = np.cumsum(np.cumsum(integ, axis=0), axis=1)
    s = (
        integ[win:, win:]
        - integ[:-win, win:]
        - integ[win:, :-win]
        + integ[:-win, :-win]
    )
    return s / float(win * win)


def compute_ssim(
    ref_y: np.ndarray,
    dist_y: np.ndarray,
    *,
    win_size: int = 11,
    crop_top: int = TAG_BAND_HEIGHT,
) -> float:
    """Compute windowed Y-plane SSIM (Wang et al. 2004, C1=(0.01*255)^2, C2=(0.03*255)^2) in pure NumPy."""
    if ref_y.shape != dist_y.shape:
        raise ValueError(f"Dimensões divergentes para SSIM: ref={ref_y.shape}, dist={dist_y.shape}")
    if win_size <= 0 or win_size % 2 == 0:
        raise ValueError(f"win_size deve ser ímpar e positivo: {win_size}")

    if crop_top > 0 and ref_y.shape[0] > crop_top:
        x = ref_y[crop_top:, :].astype(np.float64)
        y = dist_y[crop_top:, :].astype(np.float64)
    else:
        x = ref_y.astype(np.float64)
        y = dist_y.astype(np.float64)

    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2

    mu_x = _box_mean_2d(x, win_size)
    mu_y = _box_mean_2d(y, win_size)
    mu_x_sq = mu_x * mu_x
    mu_y_sq = mu_y * mu_y
    mu_xy = mu_x * mu_y

    sigma_x_sq = np.maximum(0.0, _box_mean_2d(x * x, win_size) - mu_x_sq)
    sigma_y_sq = np.maximum(0.0, _box_mean_2d(y * y, win_size) - mu_y_sq)
    sigma_xy = _box_mean_2d(x * y, win_size) - mu_xy

    num = (2.0 * mu_xy + c1) * (2.0 * sigma_xy + c2)
    den = (mu_x_sq + mu_y_sq + c1) * (sigma_x_sq + sigma_y_sq + c2)
    ssim_map = num / den
    val = float(np.mean(ssim_map))
    return round(max(-1.0, min(1.0, val)), 6)


def is_libvmaf_available() -> bool:
    """Check whether PyAV exposes the libvmaf filter without installing anything."""
    try:
        import av

        return "libvmaf" in getattr(av.filter, "filters_available", ())
    except Exception:
        return False


@dataclass(frozen=True)
class VmafResult:
    available: bool
    frames_evaluated: int
    mean: float | None
    min: float | None
    harmonic_mean: float | None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "frames_evaluated": self.frames_evaluated,
            "mean": self.mean,
            "min": self.min,
            "harmonic_mean": self.harmonic_mean,
            "error": self.error,
        }


def compute_vmaf_pairs(
    pairs: Sequence[tuple[tuple[np.ndarray, np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray, np.ndarray]]],
    *,
    fps: int = 30,
    n_threads: int = 2,
) -> VmafResult:
    """Compute real VMAF via PyAV's bundled libvmaf filter on aligned (dist_yuv, ref_yuv) pairs.

    Returns VmafResult(available=False, ...) cleanly if libvmaf is unavailable or pairs is empty.
    """
    if not pairs:
        return VmafResult(
            available=is_libvmaf_available(),
            frames_evaluated=0,
            mean=None,
            min=None,
            harmonic_mean=None,
            error="no_aligned_pairs",
        )
    if not is_libvmaf_available():
        return VmafResult(
            available=False,
            frames_evaluated=0,
            mean=None,
            min=None,
            harmonic_mean=None,
            error="libvmaf_unavailable",
        )

    import av

    ref_y0 = pairs[0][1][0]
    height, width = ref_y0.shape
    # FFmpeg libvmaf log_path on Windows handles relative paths without drive-letter colons cleanly.
    rel_log = f"_tmp_vmaf_{uuid.uuid4().hex[:12]}.json"
    orig_cwd = os.getcwd()
    try:
        with tempfile.TemporaryDirectory(prefix="vmaf_", dir=orig_cwd) as tmp_dir:
            log_abs = os.path.join(tmp_dir, rel_log)
            log_rel = os.path.relpath(log_abs, orig_cwd).replace("\\", "/")

            graph = av.filter.Graph()
            dist_src = graph.add_buffer(width=width, height=height, format="yuv420p", time_base=f"1/{max(1, fps)}")
            ref_src = graph.add_buffer(width=width, height=height, format="yuv420p", time_base=f"1/{max(1, fps)}")
            vmaf = graph.add("libvmaf", f"log_fmt=json:log_path={log_rel}:n_threads={max(1, int(n_threads))}")
            sink = graph.add("buffersink")
            dist_src.link_to(vmaf, 0, 0)
            ref_src.link_to(vmaf, 0, 1)
            vmaf.link_to(sink)
            graph.configure()

            for idx, (dist_yuv, ref_yuv) in enumerate(pairs):
                df = av.VideoFrame(width, height, "yuv420p")
                df.planes[0].update(dist_yuv[0])
                df.planes[1].update(dist_yuv[1])
                df.planes[2].update(dist_yuv[2])
                df.pts = idx

                rf = av.VideoFrame(width, height, "yuv420p")
                rf.planes[0].update(ref_yuv[0])
                rf.planes[1].update(ref_yuv[1])
                rf.planes[2].update(ref_yuv[2])
                rf.pts = idx

                dist_src.push(df)
                ref_src.push(rf)

            dist_src.push(None)
            ref_src.push(None)
            while True:
                try:
                    sink.pull()
                except av.EOFError:
                    break

            # Ensure filter graph closes file handle before reading JSON
            del graph, dist_src, ref_src, vmaf, sink
            gc.collect()

            if not os.path.exists(log_abs):
                return VmafResult(
                    available=True,
                    frames_evaluated=0,
                    mean=None,
                    min=None,
                    harmonic_mean=None,
                    error="vmaf_log_not_written",
                )
            data = json.loads(open(log_abs, encoding="utf-8").read())
            pooled = data.get("pooled_metrics", {}).get("vmaf", {})
            return VmafResult(
                available=True,
                frames_evaluated=len(data.get("frames", [])),
                mean=round(float(pooled["mean"]), 3) if "mean" in pooled else None,
                min=round(float(pooled["min"]), 3) if "min" in pooled else None,
                harmonic_mean=round(float(pooled["harmonic_mean"]), 3) if "harmonic_mean" in pooled else None,
            )
    except Exception as exc:
        return VmafResult(
            available=True,
            frames_evaluated=0,
            mean=None,
            min=None,
            harmonic_mean=None,
            error=f"{type(exc).__name__}: {exc}",
        )


def compute_quality_attribution(
    *,
    source_stats: dict[str, Any],
    pipeline_psnr_mean: float | None,
    pipeline_ssim_mean: float | None,
    pipeline_vmaf_mean: float | None,
    clean_baseline: dict[str, float | None] | None = None,
) -> dict[str, Any]:
    """Explicitly separate source quality from additional pipeline/network degradation."""
    src_psnr = float(source_stats.get("source_identity_psnr_db", PSNR_IDENTICAL_CAP_DB))
    src_ssim = float(source_stats.get("source_identity_ssim", 1.0))

    res: dict[str, Any] = {
        "source_quality": {
            "identity_psnr_db": src_psnr,
            "identity_ssim": src_ssim,
            "luma_mean": source_stats.get("luma_mean"),
            "luma_std": source_stats.get("luma_std"),
            "temporal_mad_mean": source_stats.get("temporal_mad_mean"),
        },
        "pipeline_output": {
            "psnr_y_mean_db": pipeline_psnr_mean,
            "ssim_y_mean": pipeline_ssim_mean,
            "vmaf_mean": pipeline_vmaf_mean,
        },
        "loss_vs_ideal_source": {
            "delta_psnr_db": round(src_psnr - pipeline_psnr_mean, 3) if pipeline_psnr_mean is not None else None,
            "delta_ssim": round(src_ssim - pipeline_ssim_mean, 5) if pipeline_ssim_mean is not None else None,
        },
        "additional_loss_vs_clean_loopback": None,
    }

    if clean_baseline is not None:
        base_psnr = clean_baseline.get("psnr_y_mean_db")
        base_ssim = clean_baseline.get("ssim_y_mean")
        base_vmaf = clean_baseline.get("vmaf_mean")
        res["additional_loss_vs_clean_loopback"] = {
            "baseline_psnr_y_mean_db": base_psnr,
            "baseline_ssim_y_mean": base_ssim,
            "baseline_vmaf_mean": base_vmaf,
            "delta_psnr_db": (
                round(base_psnr - pipeline_psnr_mean, 3)
                if base_psnr is not None and pipeline_psnr_mean is not None
                else None
            ),
            "delta_ssim": (
                round(base_ssim - pipeline_ssim_mean, 5)
                if base_ssim is not None and pipeline_ssim_mean is not None
                else None
            ),
            "delta_vmaf": (
                round(base_vmaf - pipeline_vmaf_mean, 3)
                if base_vmaf is not None and pipeline_vmaf_mean is not None
                else None
            ),
        }
    return res
