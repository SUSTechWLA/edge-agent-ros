"""SDD-177. Opt-in English demonstration retrieval. This module never dispatches."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from math import log, sqrt
import re

VERSION = "1.0.0"


def _words(text):
    if not isinstance(text, str) or not 0 < len(text) <= 16384:
        raise ValueError("expected bounded description")
    tokens = re.findall(r"[a-z]+", text.lower())
    if not tokens:
        raise ValueError("no English terms")
    return tokens


def _key(route):
    return sha256(json.dumps(route, separators=(",", ":")).encode()).hexdigest()


def _shortest(edges, start, goal):
    queue = deque([(start,)])
    seen = {start}
    while queue:
        path = queue.popleft()
        if path[-1] == goal:
            return path
        for node in sorted(edges.get(path[-1], ())):
            if node not in seen:
                queue.append(path + (node,))
                seen.add(node)
    raise ValueError("no demonstrated directed path")


def _dot(x, y):
    return sum(value * y.get(term, 0) for term, value in x.items())


class RouteIndex:
    """Known one-way episodes. Each (route, description) starts with an observed node."""

    def __init__(self, demonstrations):
        self._book = defaultdict(list)
        self._graph = defaultdict(set)
        count = Counter()
        prepared = {}
        for route, description in demonstrations:
            route = tuple(route)
            if (len(route) < 2 or any(type(n) is not int or n < 0 for n in route)
                    or len(set(route)) != len(route) or route in prepared):
                raise ValueError("expected a unique simple route")
            words = _words(description)
            prepared[route] = words
            count.update(set(words))
            for x, y in zip(route, route[1:]):
                self._graph[x].add(y)
        if not prepared:
            raise ValueError("missing demonstrations")
        self._idf = {word: 1 + log((len(prepared) + 1) / (n + 1)) for word, n in count.items()}
        for route in sorted(prepared, key=_key):
            self._book[route[0]].append((route, self._describe(prepared[route])))

    def _encode(self, words):
        v = {w: (1 + log(c)) * self._idf[w] for w, c in Counter(words).items() if w in self._idf}
        norm = sqrt(sum(x * x for x in v.values()))
        return {w: x / norm for w, x in v.items()}

    def _describe(self, words):
        n = len(words)
        return [self._encode(words)] + [
            self._encode(words[n * i // 3:n * (i + 1) // 3]) for i in range(3)]

    def propose(self, start, text):
        """Return four simulation proposals. No metadata other than current node."""
        if type(start) is not int or start not in self._book:
            raise ValueError("unknown starting position")
        query = self._describe(_words(text))
        candidates = self._book[start]
        scores = []
        for route, item in candidates:
            whole, *segments = [_dot(x, y) for x, y in zip(query, item)]
            scores.append((route, whole, (whole + sum(segments) / 3) / 2))
        full = max(scores, key=lambda value: value[1])[0]
        ordered = max(scores, key=lambda value: value[2])[0]
        return dict(blind=candidates[0][0], full=full, ordered=ordered,
                    goal=_shortest(self._graph, start, ordered[-1]))
