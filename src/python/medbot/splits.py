from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations

from medbot.extract import Document, service_day
from medbot.sources import Charge

MAX_PARTS = 4
MAX_POOL = 100
MAX_WORK = 600_000
MAX_WAYS = 400
PAID_BEFORE_SERVICE = timedelta(days=7)
PAID_AFTER_SERVICE = timedelta(days=120)
PAID_BEFORE_RECEIPT = timedelta(days=120)
PAID_AFTER_RECEIPT = timedelta(days=3)


@dataclass(frozen=True)
class Visit:
    doc: Document
    charges: tuple[Charge, ...]
    provider: str
    category: str

    @property
    def charge_ids(self) -> frozenset[str]:
        return frozenset(charge.charge_id for charge in self.charges)


class TooMany(Exception):
    pass


def paid_for(doc: Document, paid: date) -> bool:
    if doc.service_day is None:
        return False
    if service_day(doc.text) is None:
        return doc.service_day - PAID_BEFORE_RECEIPT <= paid <= doc.service_day + PAID_AFTER_RECEIPT
    return doc.service_day - PAID_BEFORE_SERVICE <= paid <= doc.service_day + PAID_AFTER_SERVICE


def ways(target: int, pool: Sequence[Charge]) -> list[tuple[Charge, ...]]:
    parts = [charge for charge in pool if 0 < charge.amount_cents < target]
    if len(parts) > MAX_POOL:
        return []
    at: dict[int, list[int]] = {}
    for index, charge in enumerate(parts):
        at.setdefault(charge.amount_cents, []).append(index)
    found: list[tuple[Charge, ...]] = []
    for size in range(2, min(MAX_PARTS, len(parts)) + 1):
        for head in combinations(range(len(parts)), size - 1):
            rest = target - sum(parts[index].amount_cents for index in head)
            found.extend(
                (*(parts[index] for index in head), parts[last]) for last in at.get(rest, []) if last > head[-1]
            )
            if len(found) > MAX_WAYS:
                return found
    return found


def tangles(options: list[Visit]) -> list[list[Visit]]:
    groups: list[tuple[set[str], set[str], list[Visit]]] = []
    for visit in options:
        joined = [group for group in groups if visit.charge_ids & group[0] or visit.doc.sha256 in group[1]]
        merged: tuple[set[str], set[str], list[Visit]] = (set(visit.charge_ids), {visit.doc.sha256}, [visit])
        for group in joined:
            groups.remove(group)
            merged[0].update(group[0])
            merged[1].update(group[1])
            merged[2].extend(group[2])
        groups.append(merged)
    return [group[2] for group in groups]


def pairs(edges: set[tuple[str, str]]) -> int:
    links: dict[str, list[str]] = {}
    for doc, node in edges:
        links.setdefault(doc, []).append(node)
    taken: dict[str, str] = {}

    def grow(doc: str, seen: set[str]) -> bool:
        for node in links[doc]:
            if node in seen:
                continue
            seen.add(node)
            if node not in taken or grow(taken[node], seen):
                taken[node] = doc
                return True
        return False

    return sum(grow(doc, set()) for doc in links)


def matched(group: list[Visit]) -> tuple[list[Visit], list[Visit]] | None:
    docs_of: dict[str, set[str]] = {}
    for visit in group:
        for charge_id in visit.charge_ids:
            docs_of.setdefault(charge_id, set()).add(visit.doc.sha256)
    by_edge: dict[tuple[str, str], list[Visit]] = {}
    for index, visit in enumerate(group):
        shared = [charge_id for charge_id in visit.charge_ids if len(docs_of[charge_id]) > 1]
        if len(shared) > 1:
            return None
        node = shared[0] if shared else f"own {index}"
        by_edge.setdefault((visit.doc.sha256, node), []).append(visit)
    edges = set(by_edge)
    top = pairs(edges)
    sure: list[Visit] = []
    unsure: list[Visit] = []
    for edge, visits in by_edge.items():
        rest = {other for other in edges if other[0] != edge[0] and other[1] != edge[1]}
        if 1 + pairs(rest) < top:
            continue
        if len(visits) == 1 and pairs(edges - {edge}) < top:
            sure.extend(visits)
        else:
            unsure.extend(visits)
    return sure, unsure


def layered(group: list[Visit], budget: list[int]) -> tuple[list[Visit], list[Visit]]:
    by_doc: dict[str, list[Visit]] = {}
    for visit in sorted(group, key=lambda visit: (visit.charges[-1].day, visit.doc.sha256), reverse=True):
        by_doc.setdefault(visit.doc.sha256, []).append(visit)
    docs = list(by_doc.values())
    ahead: list[frozenset[str]] = [frozenset()] * (len(docs) + 1)
    for index in range(len(docs) - 1, -1, -1):
        ahead[index] = ahead[index + 1].union(*(visit.charge_ids for visit in docs[index]))
    floor = greedy(docs)
    layers: list[dict[frozenset[str], int]] = [{frozenset(): 0}]
    for index, options in enumerate(docs):
        nxt: dict[frozenset[str], int] = {}
        for used, count in layers[index].items():
            budget[0] -= len(options) + 1
            if budget[0] < 0:
                raise TooMany
            for pick, gain in moves(options, used):
                key = (used | pick) & ahead[index + 1]
                total = count + gain
                budget[0] -= len(docs) - index
                if total + room(docs, index + 1, key) < floor:
                    continue
                if nxt.get(key, -1) < total:
                    nxt[key] = total
        layers.append(nxt)
    rest: list[dict[frozenset[str], int]] = [{} for _ in layers]
    rest[-1] = dict.fromkeys(layers[-1], 0)
    for index in range(len(docs) - 1, -1, -1):
        for used in layers[index]:
            best = -1
            for pick, gain in moves(docs[index], used):
                after = rest[index + 1].get((used | pick) & ahead[index + 1])
                if after is not None:
                    best = max(best, gain + after)
            if best >= 0:
                rest[index][used] = best
    top = rest[0].get(frozenset(), 0)
    sure: list[Visit] = []
    unsure: list[Visit] = []
    for index, options in enumerate(docs):
        chosen: set[frozenset[str]] = set()
        for used, count in layers[index].items():
            for pick, gain in moves(options, used):
                after = rest[index + 1].get((used | pick) & ahead[index + 1])
                if after is not None and count + gain + after == top:
                    chosen.add(pick)
        for visit in options:
            if visit.charge_ids not in chosen:
                continue
            (sure if chosen == {visit.charge_ids} else unsure).append(visit)
    return sure, unsure


def moves(options: list[Visit], used: frozenset[str]) -> list[tuple[frozenset[str], int]]:
    return [(frozenset(), 0), *((visit.charge_ids, 1) for visit in options if not visit.charge_ids & used)]


def room(docs: list[list[Visit]], start: int, used: frozenset[str]) -> int:
    return sum(any(not visit.charge_ids & used for visit in options) for options in docs[start:])


def greedy(docs: list[list[Visit]]) -> int:
    used: set[str] = set()
    count = 0
    for options in docs:
        for visit in sorted(options, key=lambda visit: [charge.day for charge in visit.charges]):
            if not visit.charge_ids & used:
                used |= visit.charge_ids
                count += 1
                break
    return count


def settle(options: list[Visit], flooded: frozenset[str] = frozenset()) -> tuple[list[Visit], list[Visit]]:
    sure: list[Visit] = []
    unsure: list[Visit] = []
    budget = [MAX_WORK]
    for group in tangles(options):
        found: tuple[list[Visit], list[Visit]]
        try:
            if any(visit.doc.sha256 in flooded for visit in group):
                raise TooMany
            found = matched(group) or layered(group, budget)
        except TooMany:
            found = ([], group)
        sure.extend(found[0])
        unsure.extend(found[1])
    return sorted(sure, key=lambda visit: visit.charges[0].day), sorted(unsure, key=lambda visit: visit.charges[0].day)
