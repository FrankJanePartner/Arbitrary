"""Deterministic bounded cycles and bounded hypothetical sizing."""
from decimal import Decimal

from ..models import Hop, Route


DEFAULT_SIZES = ("1", "5", "10", "25", "50", "100", "250", "500")


def research_sizes(values=DEFAULT_SIZES, decimals=6, maximum="500"):
    if not 1 <= len(values) <= 16:
        raise ValueError("one to sixteen research sizes required")
    amounts = []
    for value in values:
        amount = Decimal(value)
        if not amount.is_finite() or not 0 < amount <= Decimal(maximum):
            raise ValueError("research amount outside capital ceiling")
        raw = amount * 10**decimals
        if raw != raw.to_integral_value():
            raise ValueError("amount exceeds token precision")
        amounts.append(int(raw))
    if len(set(amounts)) != len(amounts):
        raise ValueError("duplicate sizes")
    return sorted(amounts)


def refinement_sizes(samples, ceiling, count=2, scores=None):
    """Midpoints around best observed score; never extrapolate profitability."""
    if not 0 <= count <= 8 or ceiling <= 0:
        raise ValueError("invalid refinement bounds")
    valid = sorted((a, scores[a] if scores is not None else out - a)
                   for a, out in samples if 0 < a <= ceiling and (scores is None or a in scores))
    if not valid or max(s for _, s in valid) <= 0:
        return []
    best = max(range(len(valid)), key=lambda i: valid[i][1])
    tested = {a for a, _ in valid}
    proposals = []
    for neighbor in (best - 1, best + 1):
        if 0 <= neighbor < len(valid):
            middle = (valid[best][0] + valid[neighbor][0]) // 2
            if middle not in tested and 0 < middle <= ceiling:
                proposals.append(middle)
    return sorted(set(proposals))[:count]


def bounded_cycles(pools, start, chain_id, max_routes=256, max_expansions=5000):
    if not 1 <= max_routes <= 2048 or not 1 <= max_expansions <= 100000:
        raise ValueError("invalid graph bounds")
    edges, seen = {}, set()
    for pool in pools:
        identity = pool.address.lower()
        if identity in seen:
            continue
        seen.add(identity)
        for a, b in ((pool.token0, pool.token1), (pool.token1, pool.token0)):
            edges.setdefault(a.lower(), []).append(Hop(kind=pool.venue.kind,
                router=pool.venue.router, pool=pool.address, token_in=a, token_out=b, fee=pool.fee))
    result, expansions = [], 0
    start = start.lower()

    def visit(current, path, tokens, used):
        nonlocal expansions
        for hop in edges.get(current, []):
            if expansions >= max_expansions or len(result) >= max_routes:
                return
            expansions += 1
            if hop.pool.lower() in used:
                continue
            nxt = hop.token_out.lower()
            if nxt == start and len(path) >= 1:
                result.append(Route(chain_id=chain_id, hops=path + [hop]))
            elif len(path) < 2 and nxt not in tokens:
                visit(nxt, path + [hop], tokens | {nxt}, used | {hop.pool.lower()})

    visit(start, [], {start}, set())
    # Interleave first pools to avoid exhausting quotes in one venue's subgraph.
    groups = {}
    for route in result:
        groups.setdefault(route.hops[0].pool.lower(), []).append(route)
    ordered = [g[i] for i in range(max(map(len, groups.values()), default=0))
               for g in groups.values() if i < len(g)]
    return ordered, {"expansions": expansions, "bounded": expansions >= max_expansions
                    or len(result) >= max_routes}
