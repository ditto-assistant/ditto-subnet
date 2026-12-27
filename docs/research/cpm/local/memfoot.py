"""Process memory footprint on macOS, including Metal/MPS allocations.

RSS hides GPU memory on Apple silicon; `phys_footprint` (what Activity
Monitor and `top -stats mem` show) does not. Read it, and the lifetime peak,
from proc_pid_rusage(RUSAGE_INFO_V4) without spawning `top`.
"""

from __future__ import annotations

import ctypes
import os

_libc = ctypes.CDLL("libc.dylib", use_errno=True)
_RUSAGE_INFO_V4 = 4
# rusage_info_v4: 16-byte uuid, then uint64 fields. v2 index 7 is
# ri_phys_footprint; v4 index 28 is ri_lifetime_max_phys_footprint.
_PHYS, _LIFETIME_MAX = 7, 28


class _Info(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("f", ctypes.c_uint64 * 40)]


def _read(pid: int | None = None) -> _Info:
    info = _Info()
    rc = _libc.proc_pid_rusage(pid or os.getpid(), _RUSAGE_INFO_V4, ctypes.byref(info))
    if rc != 0:
        raise OSError(ctypes.get_errno(), "proc_pid_rusage failed")
    return info


def footprint_gb(pid: int | None = None) -> float:
    return _read(pid).f[_PHYS] / 2**30


def peak_footprint_gb(pid: int | None = None) -> float:
    return _read(pid).f[_LIFETIME_MAX] / 2**30


if __name__ == "__main__":
    import sys

    p = int(sys.argv[1]) if len(sys.argv) > 1 else None
    print(f"footprint {footprint_gb(p):.2f} GB, peak {peak_footprint_gb(p):.2f} GB")
