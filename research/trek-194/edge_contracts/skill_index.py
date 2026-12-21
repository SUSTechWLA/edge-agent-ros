"""Lossless candidate selection for a versioned snapshot of validated skills.

Every template has at least one fixed literal. A full match necessarily
contains any chosen substring of that literal, and one of the aliases of
each slot. Index the least frequent of those necessary conditions. No
ordering, score, candidate limit or fuzzy match can hide a second match.
"""
from collections import Counter, defaultdict
from string import Formatter

from edge_contracts import skill_family

_WIDTH = 5


def _grams(value):
    width = min(_WIDTH, len(value))
    return {value[i:i + width] for i in range(len(value) - width + 1)}


def _features(family):
    literals = [{g for literal, *_ in Formatter().parse(template) if literal for g in _grams(literal)}
                for template in family["templates"]]
    slots = [[_grams(alias) for alias in aliases] for aliases in family["slots"].values()]
    return literals, slots


def _keys(literals, slots, counts):
    def rare(grams):
        return min(grams, key=lambda g: (counts[g], -len(g), g))

    # A slot is usable only if we cover *all* its aliases. Prefer literals
    # when equally selective, as they tend to have fewer false positives.
    alternatives = [{rare(grams) for grams in slot} for slot in slots]
    for literal in literals:
        choices = [{rare(literal)}, *alternatives]
        yield from min(choices, key=lambda group: sum(counts[g] for g in group))


class SkillIndex:
    """Built once from an owned, validated manifest list, then read-only."""

    def __init__(self, skills):
        self._skills = tuple(skills)
        self._by_id = {}
        self.direct = tuple(s for s in self if s["workflow_kind"] == "direct_workflow")
        self.repeats = tuple(s for s in self if "repeat_request" in s) + self.direct
        self.feedback = tuple(s for s in self if s["workflow_kind"] == "feedback_workflow")
        self._patterns = {}
        counts = Counter()
        features = {}
        for ordinal, skill in enumerate(self):
            name = skill["id"]
            self._by_id[name] = None if name in self._by_id else skill
            if "request_family" not in skill:
                continue
            family = skill["request_family"]
            self._patterns[ordinal] = skill_family.compile_family(family)
            literals, slots = features[ordinal] = _features(family)
            counts.update(set().union(*literals, *(grams for slot in slots for grams in slot)))
        postings = defaultdict(list)
        for ordinal, (literals, slots) in features.items():
            for key in set(_keys(literals, slots, counts)):
                postings[key].append(ordinal)
        self._postings = dict(postings)
        self._widths = frozenset(map(len, postings))

    def __len__(self):
        return len(self._skills)

    def __iter__(self):
        return iter(self._skills)

    def __getitem__(self, index):
        return self._skills[index]

    def lookup(self, skill_id):
        return self._by_id.get(skill_id)

    def candidate_ordinals(self, text):
        if not isinstance(text, str) or len(text) > 512:
            return []
        text = text.strip()
        hits = set()
        for width in self._widths:
            for i in range(len(text) - width + 1):
                hits.update(self._postings.get(text[i:i + width], ()))
        return sorted(hits)

    def family_matches(self, text):
        matches = []
        for i in self.candidate_ordinals(text):
            skill = self[i]
            args = skill_family.bind_request(skill["request_family"], text, patterns=self._patterns[i])
            if args is not None:
                if self.lookup(skill["id"]) is None:
                    raise ValueError("skill.duplicate_id")
                matches.append((skill, args))
        return matches

    def match_family(self, text, caps, *, catalog=None):
        return skill_family.resolve_matches(self.family_matches(text), caps, text=text, catalog=catalog)
