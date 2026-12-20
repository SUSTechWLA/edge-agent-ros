"""SDD-140. Replay confirmed segments from the same survey, under current clearance."""
import math

from navigation.route_experience import recall, length


def landmarks(trail):
    """Choose two distinct measured stops on the return, separated in space."""
    n = len(trail)-1
    total = length(trail)
    distance = [length(trail[:i+1]) for i in range(n+1)]
    candidates = []
    for i in range(2,n):
        for j in range(1,i):
            if min(math.dist(trail[a],trail[b]) for a,b in
                   ((n,i),(n,j),(i,j),(i,0),(j,0))) < 1.5:
                continue
            cost = abs(distance[i]-total*2/3) + abs(distance[j]-total/3)
            candidates.append((cost, i, j))
    if not candidates:
        raise ValueError("insufficient independent survey stops")
    _, i, j = min(candidates)
    return [i,j]


def link_segments(book, epoch, start, trail, first, last, admitted):
    """Use only contiguous, revalidated legs. Never infer a route across an unobserved gap."""
    if not 0 <= last < first < len(trail) or math.dist(start,trail[first])>.18:
        return None
    path = [list(start)]
    sources = []
    for j in range(first,last,-1):
        leg = recall(book, epoch, path[-1], trail[j-1], admitted)
        if not leg or leg["learned_from"] in sources:
            return None
        sources.append(leg["learned_from"])
        path.extend(leg["path"][1:])
    size = length(path)
    # Avoid replaying exploratory loops. Prefer fresh ROAM on long detours.
    if len(path)>256 or size > 1.28*math.dist(path[0],path[-1]) or not admitted(path):
        return None
    return dict(path=path, goal=path[-1], length=size, source="roam_verified_reuse",
                learned_from=sources[0], linked_operations=sources, legs=len(sources))


def recheck_suffix(position, path, admitted, *, exploratory=False):
    """Recover an interrupted ROAM plan after a confirmed stop, never cut across unknown cells."""
    if len(path)<2:
        return None
    closest=min(range(len(path)), key=lambda i: math.dist(position,path[i]))
    if math.dist(position,path[closest])>.8:
        return None
    # Re-anchor at the closest point on the next observed chord.
    for index in (closest+1,closest):
        if index>=len(path) or math.dist(position,path[index])>.85:
            continue
        result=[list(position)]+path[index:]
        if len(result)>256:
            continue
        ok=admitted(result)
        if ok and length(result)>.19 and math.dist(position,result[-1])>.19:
            return result
        if exploratory and not ok:
            # Discovery authorizes a shorter view, never a different destination
            # for an explicit point-to-point request.
            for n in range(len(result)-1,1,-1):
                if math.dist(position,result[n-1])>=1.0 and admitted(result[:n]):
                    return result[:n]
    return None
