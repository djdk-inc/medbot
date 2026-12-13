from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from medbot.extract import Document, service_day
from medbot.sources import Charge

MAX_PARTS = 4
MAX_POOL = 100
MAX_WORK = 300_000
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
    parts = sorted((charge for charge in pool if 0 < charge.amount_cents < target), key=lambda c: c.amount_cents)
    if len(parts) > MAX_POOL or not reachable(target, [charge.amount_cents for charge in parts]):
        return []
    amounts = [charge.amount_cents for charge in parts]
    at: dict[int, list[int]] = {}
    for index, amount in enumerate(amounts):
        at.setdefault(amount, []).append(index)
    found: list[tuple[Charge, ...]] = []

    def grow(start: int, need: int, total: int, picked: tuple[int, ...]) -> bool:
        if need == 0:
            found.extend(
                (*(parts[index] for index in picked), parts[last])
                for last in at.get(target - total, [])
                if last > picked[-1]
            )
            return len(found) > MAX_WAYS
        for index in range(start, len(amounts)):
            if total + amounts[index] * (need + 1) > target:
                break
            if total + amounts[index] + amounts[-1] * need < target:
                continue
            if grow(index + 1, need - 1, total + amounts[index], (*picked, index)):
                return True
        return False

    for size in range(2, min(MAX_PARTS, len(parts)) + 1):
        if grow(0, size - 1, 0, ()):
            break
    return found


def reachable(target: int, amounts: list[int]) -> bool:
    counts: dict[int, int] = {}
    for amount in amounts:
        counts[amount] = counts.get(amount, 0) + 1
    values = sorted(counts)
    pairs = {
        first + second
        for index, first in enumerate(values)
        for second in values[index:]
        if first != second or counts[first] > 1
    }
    return (
        target in pairs
        or any(target - value in pairs for value in values)
        or (len(amounts) > 3 and any(target - pair in pairs for pair in pairs))
    )


def tangles(options: list[Visit]) -> list[list[Visit]]:
    parent: dict[str, str] = {}

    def root(node: str) -> str:
        while parent.setdefault(node, node) != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for visit in options:
        anchor = root("doc " + visit.doc.sha256)
        for charge_id in visit.charge_ids:
            parent[root("charge " + charge_id)] = anchor
    groups: dict[str, list[Visit]] = {}
    for visit in options:
        groups.setdefault(root("doc " + visit.doc.sha256), []).append(visit)
    return list(groups.values())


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
    for group in tangles(options):
        found: tuple[list[Visit], list[Visit]]
        budget = [MAX_WORK]
        try:
            if any(visit.doc.sha256 in flooded for visit in group):
                raise TooMany
            found = matched(group) or layered(group, budget)
        except TooMany:
            found = ([], group)
        sure.extend(found[0])
        unsure.extend(found[1])
    return sorted(sure, key=lambda visit: visit.charges[0].day), sorted(unsure, key=lambda visit: visit.charges[0].day)
