"""Streaming signal-processing primitives used by the Atlas digital twin.

Everything here is pure Python (stdlib only) and updates one sample at a time,
so the twin can run on a Raspberry-Pi-class host without NumPy.  Per-sample
cost is O(1) except the sliding quantile (O(W) memmove on a sorted list) and the
Hampel window (O(w log w) with w = 11).
"""
from __future__ import annotations

import bisect
import math
from collections import deque
from typing import Deque, List, Optional, Tuple

MAD_TO_SIGMA = 1.4826          # MAD -> sigma for Gaussian data
MEANABS_TO_SIGMA = 1.2533      # E|x| -> sigma for Gaussian data (sqrt(pi/2))


def median(values: List[float]) -> float:
    s = sorted(values)
    n = len(s)
    m = n // 2
    return s[m] if n % 2 else 0.5 * (s[m - 1] + s[m])


class Hampel:
    """Streaming (trailing-window) Hampel identifier.

    The window stores *raw* samples, never the replaced values, so a genuine
    level shift is accepted once it fills more than half of the window
    (about w/2 samples) instead of being rejected for ever.  ``floor`` is a
    lower bound on the scatter estimate (in signal units) that prevents false
    rejections when the signal is quantised and the MAD collapses to zero.
    """

    def __init__(self, window: int = 11, k: float = 3.0, floor: float = 0.0, min_samples: int = 5):
        self.window = window
        self.k = k
        self.floor = floor
        self.min_samples = min_samples
        self.buf: Deque[float] = deque(maxlen=window)

    def update(self, x: float) -> Tuple[float, bool]:
        self.buf.append(x)
        if len(self.buf) < self.min_samples:
            return x, False
        vals = list(self.buf)
        med = median(vals)
        mad = median([abs(v - med) for v in vals])
        scale = max(MAD_TO_SIGMA * mad, self.floor)
        if abs(x - med) > self.k * scale:
            return med, True
        return x, False


class EMA:
    def __init__(self, alpha: float, x0: Optional[float] = None):
        self.alpha = alpha
        self.x = x0

    def update(self, v: float) -> float:
        self.x = v if self.x is None else self.x + self.alpha * (v - self.x)
        return self.x

    @staticmethod
    def alpha_from_tau(dt: float, tau: float) -> float:
        return 1.0 - math.exp(-dt / tau)


class Kalman1D:
    """Scalar random-walk Kalman filter.  ``missing=True`` skips the
    measurement update (used when the Hampel stage rejected the sample)."""

    def __init__(self, q: float, r: float, p0: Optional[float] = None):
        self.q = q
        self.r = r
        self.x: Optional[float] = None
        self.p = p0 if p0 is not None else r

    def update(self, z: float, missing: bool = False) -> float:
        if self.x is None:
            self.x = z
            self.p = self.r
            return z
        self.p += self.q
        if not missing:
            k = self.p / (self.p + self.r)
            self.x += k * (z - self.x)
            self.p *= 1.0 - k
        return self.x

    @property
    def gain(self) -> float:
        return self.p / (self.p + self.r)


class HoltDamped:
    """Holt's linear trend with damping (Gardner & McKenzie, 1985)."""

    def __init__(self, alpha: float = 0.15, beta: float = 0.02, phi: float = 0.995):
        self.alpha, self.beta, self.phi = alpha, beta, phi
        self.level: Optional[float] = None
        self.trend = 0.0

    def update(self, y: float) -> None:
        if self.level is None:
            self.level = y
            return
        prev = self.level
        self.level = self.alpha * y + (1 - self.alpha) * (prev + self.phi * self.trend)
        self.trend = self.beta * (self.level - prev) + (1 - self.beta) * self.phi * self.trend

    def forecast(self, h: int) -> Optional[float]:
        if self.level is None:
            return None
        if self.phi == 1.0:
            damp = float(h)
        else:
            damp = self.phi * (1 - self.phi ** h) / (1 - self.phi)
        return self.level + damp * self.trend


class Cusum:
    """Two-sided tabular CUSUM (Page, 1954) on standardised observations."""

    def __init__(self, k: float = 0.5, h: float = 5.0):
        self.k, self.h = k, h
        self.pos = 0.0
        self.neg = 0.0

    def update(self, z: float) -> Tuple[bool, bool]:
        self.pos = max(0.0, self.pos + z - self.k)
        self.neg = max(0.0, self.neg - z - self.k)
        return self.pos > self.h, self.neg > self.h

    def reset(self) -> None:
        self.pos = self.neg = 0.0

    @property
    def level(self) -> float:
        """Largest CUSUM statistic relative to its threshold (>=1 means alarm)."""
        return max(self.pos, self.neg) / self.h


class WindowSlope:
    """Least-squares slope over the last ``n`` samples in O(1) per update.

    Uses the running sums S1 = sum(y_i), S2 = sum(i*y_i) and the shift identity
    S2' = S2 - S1 + y_0 + (n-1) y_new.  Values are stored relative to the first
    sample to limit round-off and the sums are recomputed exactly every
    ``refresh`` updates.
    """

    def __init__(self, n: int, refresh: int = 20000):
        if n < 3:
            raise ValueError("window must be >= 3")
        self.n = n
        self.buf: Deque[float] = deque()
        self.s1 = 0.0
        self.s2 = 0.0
        self.ref: Optional[float] = None
        self.count = 0
        self.refresh = refresh
        # constants of the closed-form regression
        self._xbar = (n - 1) / 2.0
        self._sxx = n * (n * n - 1) / 12.0

    def update(self, y: float) -> Optional[float]:
        if self.ref is None:
            self.ref = y
        v = y - self.ref
        if len(self.buf) < self.n:
            self.s2 += len(self.buf) * v
            self.s1 += v
            self.buf.append(v)
        else:
            y0 = self.buf.popleft()
            self.s2 = self.s2 - self.s1 + y0 + (self.n - 1) * v
            self.s1 = self.s1 - y0 + v
            self.buf.append(v)
            self.count += 1
            if self.count % self.refresh == 0:
                self.s1 = sum(self.buf)
                self.s2 = sum(i * b for i, b in enumerate(self.buf))
        if len(self.buf) < self.n:
            return None
        return (self.s2 - self._xbar * self.s1) / self._sxx

    @property
    def ready(self) -> bool:
        return len(self.buf) >= self.n

    @property
    def current(self) -> float:
        """Slope (per step) of the current window; 0 until the window is full."""
        if len(self.buf) < self.n:
            return 0.0
        return (self.s2 - self._xbar * self.s1) / self._sxx


class SlidingQuantile:
    """Sliding-window quantile via a sorted list (bisect)."""

    def __init__(self, window: int):
        self.window = window
        self.fifo: Deque[float] = deque()
        self.sorted: List[float] = []

    def update(self, x: float) -> None:
        if len(self.fifo) == self.window:
            old = self.fifo.popleft()
            del self.sorted[bisect.bisect_left(self.sorted, old)]
        self.fifo.append(x)
        bisect.insort(self.sorted, x)

    def quantile(self, q: float) -> Optional[float]:
        n = len(self.sorted)
        if n == 0:
            return None
        pos = q * (n - 1)
        lo = int(math.floor(pos))
        hi = min(lo + 1, n - 1)
        frac = pos - lo
        return self.sorted[lo] * (1 - frac) + self.sorted[hi] * frac

    def __len__(self) -> int:
        return len(self.fifo)
