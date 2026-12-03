# -*- coding: utf-8 -*-
"""
Created on Mon Jun 15 14:58:17 2026

@author: mm4114
"""
import random, math

def rand_int_uniform_hazard(min_val=1, max_val=10, hazard_rate=None):
    """Sample a capped geometric distribution over inclusive integer bounds.

    ``hazard_rate`` is the probability of an event at each integer step,
    in ``(0, 1]``. If omitted, use the existing ideal-hazard convention.
    Samples beyond ``max_val`` are clamped to that bound.

    Raises:
        ValueError: If the bounds are reversed or the supplied hazard is
            non-finite or outside ``(0, 1]``.
    """
    if max_val < min_val:
        raise ValueError("max_val must be greater than or equal to min_val.")
    h = _ideal_hazard(min_val, max_val) if hazard_rate is None else float(hazard_rate)
    if not math.isfinite(h) or not 0 < h <= 1:
        raise ValueError("hazard_rate must be finite and in (0, 1].")
    if min_val == max_val or h == 1:
        return min_val

    u = random.random()

    k = math.floor(
        math.log1p(-u) /
        math.log1p(-h)
    )

    return min(min_val + k, max_val)

def rand_float_uniform_hazard(min_val=1.0, max_val=10.0, hazard_rate=None):
    """Sample a float from a capped exponential distribution.

    By default, the rate is the continuous analogue of the convention used
    by :func:`rand_int_uniform_hazard`: for a range of width ``w``, the
    survival probability at the upper bound is ``1 / (w + 1)``. Values that
    would exceed ``max_val`` are clamped to that bound.

    Args:
        min_val: Inclusive lower bound.
        max_val: Inclusive upper bound.
        hazard_rate: Optional positive, finite exponential rate per unit of
            the bounds (not a per-step probability). Defaults to
            ``log(1 + w) / w`` for a nonzero range width ``w``.

    Returns:
        A float in ``[min_val, max_val]``.

    Raises:
        ValueError: If either bound is non-finite, ``max_val < min_val``,
            or the supplied hazard rate is non-finite or non-positive.
    """
    min_val = float(min_val)
    max_val = float(max_val)
    if not math.isfinite(min_val) or not math.isfinite(max_val):
        raise ValueError("Bounds must be finite numbers.")
    if max_val < min_val:
        raise ValueError("max_val must be greater than or equal to min_val.")

    rate = None if hazard_rate is None else float(hazard_rate)
    if rate is not None and (not math.isfinite(rate) or rate <= 0):
        raise ValueError("hazard_rate must be finite and positive.")

    width = max_val - min_val
    if width == 0:
        return min_val

    if rate is None:
        # Match the integer sampler's survival probability at its cap.
        rate = math.log1p(width) / width
    offset = -math.log1p(-random.random()) / rate
    return min(min_val + offset, max_val)


def _ideal_hazard(min_val=1, max_val=10):
    N = max_val - min_val + 1

    if N == 1:
        return 1.0

    return 1 - N**(-1/(N-1))

