"""Disk accounting for Agora. Inspect external CLI directories without touching files."""
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MB = 1_000_000
RESERVE = 5 * 1024**3


class StorageLimit(Exception):
    pass


def tree_bytes(path: Path, *, allocated=False) -> int:
    def fail(error):
        raise error

    total = 0
    seen = set()
    for base, _, names in os.walk(path, onerror=fail):
        for name in names:
            try:
                entry = (Path(base) / name).lstat()
            except FileNotFoundError:  # an external app rotated a file
                continue
            key = (entry.st_dev, entry.st_ino)
            if entry.st_nlink > 1:
                if key in seen:
                    continue
                seen.add(key)
            total += entry.st_blocks * 512 if allocated else entry.st_size
    return total


def guard(path: Path, extra=0, quota=500 * MB):
    """Check a snapshot. Mutating callers must hold their write lock until commit."""
    if extra < 0:
        raise ValueError("negative reservation")
    if shutil.disk_usage(path).free - extra < RESERVE:
        raise StorageLimit("卷剩余空间不足 5 GiB")
    used = tree_bytes(path)
    if used + extra > quota:
        raise StorageLimit("预计超过目录配额")
    return {"bytes": used, "limit": quota, "warning": used + extra >= quota * .85}
