"""MEL-0078 offline: PYTHONPATH=agent python agent/tests/benchmark_video_scaling.py."""
import platform
import statistics
import time

import av
import numpy as np

from consoleagent.webrtc import make_video_track


def main():
    print(f'{platform.python_version()=} PyAV={av.__version__} numpy={np.__version__}')
    rng = np.random.default_rng(78)
    for layout in ('contiguous', 'mss-bgra-view'):
        raw = rng.integers(0, 256, (1080, 1920, 4 if layout == 'mss-bgra-view' else 3), dtype=np.uint8)
        rgb = raw[:, :, 2::-1] if layout == 'mss-bgra-view' else raw
        track = make_video_track(lambda: rgb)

        def before():
            arr = rgb[::2, ::2]
            arr = np.ascontiguousarray(arr[:arr.shape[0] // 2 * 2, :arr.shape[1] // 2 * 2])
            return av.VideoFrame.from_ndarray(arr, format='rgb24')

        for name, grab in [('before', before), ('after', lambda: track._grab()[0])]:
            for _ in range(30):
                grab()
            samples = []
            for _ in range(300):
                start = time.perf_counter()
                frame = grab()
                samples.append((time.perf_counter() - start) * 1000)
            print(f'{layout} {name} {frame.width}x{frame.height}: '
                  f'median={statistics.median(samples):.3f} ms p95={np.percentile(samples, 95):.3f} ms')
        track.stop()


if __name__ == '__main__':
    main()
