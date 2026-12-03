from __future__ import annotations

import math

MIN_EDGE_WIDTH = 0
MAX_EDGE_WIDTH = 20


def normalized_pointwise_mutual_information(
    n_x: float,
    n_y: float,
    n_xy: float,
    N: float,
    n_threshold: int,
    below_threshold_default: float = MIN_EDGE_WIDTH / MAX_EDGE_WIDTH,
    *,
    support: float | None = None,
    min_support: float = 1,
    shrinkage: float = 0.0,
):
    """Document-level NPMI = log(p_xy / (p_x p_y)) / -log(p_xy), in [-1, 1].

    ``n_x``, ``n_y``, ``n_xy`` and ``N`` must be counted in the same unit (all
    article counts, or all sums of the same article weights); counts above ``N``
    are clipped to ``N``.

    Low-evidence guards:
      * ``n_threshold`` -- either entity in fewer articles: score capped at
        ``below_threshold_default``;
      * ``support`` (unweighted number of articles where x and y co-occur;
        defaults to ``n_xy``) below ``min_support``: ``below_threshold_default``.
        A pair seen together once scores up to 1.0 by chance alone;
      * ``shrinkage`` k > 0 multiplies the score by support / (support + k), so
        pairs with little evidence move toward 0 (no association).
    """
    if n_x <= 0 or n_y <= 0 or n_xy <= 0 or N <= 0:
        return below_threshold_default
    support = n_xy if support is None else support
    if support < min_support:
        return below_threshold_default

    p_x = min(n_x / N, 1.0)
    p_y = min(n_y / N, 1.0)
    p_xy = min(n_xy / N, p_x, p_y)

    if p_xy >= 1.0 - 1e-9:
        npmi = 1.0  # every article mentions both: -log(p_xy) would be 0
    else:
        npmi = -1 + (math.log2(p_x) + math.log2(p_y)) / math.log2(p_xy)

    if shrinkage > 0:
        npmi *= support / (support + shrinkage)

    if n_x < n_threshold or n_y < n_threshold:
        npmi = min(npmi, below_threshold_default)

    return npmi
