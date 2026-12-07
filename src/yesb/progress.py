"""Transfer progress: a live ASCII bar on a terminal's stderr while bytes move."""

import sys
import threading


def size(count):
    """Bytes as ls -h prints them: 512, 4.0K, 487K, 1.2M."""
    value, unit = float(count), ""
    for unit in ("", "K", "M", "G"):
        if value < 1024 or unit == "G":
            break
        value /= 1024
    if not unit:
        return str(count)
    return f"{value:.1f}{unit}" if value < 10 else f"{value:.0f}{unit}"


class Bar:
    """Callable with each chunk's byte count; draws nothing when stderr is not a terminal."""

    WIDTH = 20

    def __init__(self, line, total):
        self.line, self.total, self.done = line, total, 0
        self.live = sys.stderr.isatty() and total > 0
        self.lock = threading.Lock()

    def __call__(self, count):
        with self.lock:
            self.done += count
            if self.live:
                filled = self.WIDTH * min(self.done, self.total) // self.total
                bar = "#" * filled + "." * (self.WIDTH - filled)
                percent = 100 * min(self.done, self.total) // self.total
                sys.stderr.write(f"\r\x1b[K{self.line}  [{bar}] {percent:3d}%  {size(self.done)}/{size(self.total)}")
                sys.stderr.flush()

    def clear(self):
        if self.live:
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()
