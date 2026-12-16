"""Read-only host IPv4 UDP counters, never a per-socket drop measurement."""
import ctypes
import sys
import time


class _UdpStats(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in
                ('in_datagrams', 'no_ports', 'in_errors', 'out_datagrams', 'num_addrs')]


def _windows_reader():
    if sys.platform != 'win32':
        return None
    api = ctypes.WinDLL('iphlpapi.dll').GetUdpStatistics
    api.argtypes = [ctypes.POINTER(_UdpStats)]
    api.restype = ctypes.c_uint32

    def read():
        stats = _UdpStats()
        if api(ctypes.byref(stats)) != 0:
            raise OSError('GetUdpStatistics failed')
        return {key: int(getattr(stats, key)) for key in ('in_datagrams', 'in_errors', 'no_ports')}
    return read


class UdpHostDiagnostics:
    """One API read per snapshot; decreasing counters invalidate one window.

    InErrors aggregates causes and sockets. RcvbufErrors is not exposed here.
    No subprocesses, privileges, addresses, payloads or per-packet hooks.
    """
    def __init__(self, reader=None, clock=None):
        self.clock = clock or time.monotonic
        self.reader = reader
        if reader is None:
            try:
                self.reader = _windows_reader()
            except Exception:
                self.reader = None
        self.previous = None
        self.at = self.clock()
        self.snapshot()  # Baseline before the first reporting window.

    def snapshot(self):
        now = self.clock()
        row = dict(scope='host_ipv4', source='GetUdpStatistics', status='unavailable',
                   window_start_s=self.at, window_end_s=now,
                   in_datagrams_delta=None, in_errors_delta=None, no_ports_delta=None,
                   socket_drops=None, rcvbuf_errors=None)
        try:
            current = self.reader() if self.reader else None
        except Exception:
            current = None
        if current is not None:
            if self.previous is None:
                row['status'] = 'baseline'
            elif any(current[key] < self.previous[key] for key in current):
                row['status'] = 'counter_reset_or_wrap'
            else:
                row['status'] = 'ok'
                row.update({key + '_delta': current[key] - self.previous[key] for key in current})
        self.previous, self.at = current, now
        return row
