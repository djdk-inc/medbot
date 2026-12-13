import json
import re
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from medbot.effects import read_jsonl

Network = Literal["in_network", "out_of_network", "unknown"]
Json = dict[str, Any]

ACCEPT = "application/fhir+json, application/json;q=0.9, text/html;q=0.8"
FHIR_TYPES = frozenset(
    {
        "PractitionerRole",
        "Practitioner",
        "Organization",
        "OrganizationAffiliation",
        "InsurancePlan",
        "Location",
        "HealthcareService",
        "Endpoint",
        "Network",
        "metadata",
    }
)
TITLES = frozenset(
    {
        "dr",
        "doctor",
        "md",
        "do",
        "dds",
        "dmd",
        "od",
        "dpm",
        "phd",
        "psyd",
        "np",
        "pa",
        "pac",
        "rn",
        "aprn",
        "arnp",
        "fnp",
        "lcsw",
        "lmhc",
        "facs",
        "jr",
        "sr",
        "ii",
        "iii",
        "mr",
        "mrs",
        "ms",
    }
)
PARTICLES = frozenset(
    {
        "de",
        "del",
        "della",
        "la",
        "le",
        "van",
        "von",
        "der",
        "den",
        "da",
        "di",
        "du",
        "dos",
        "das",
        "st",
        "ter",
        "ten",
        "al",
        "el",
        "bin",
        "ibn",
    }
)
FILLER = frozenset({"the", "inc", "llc", "pllc", "pc", "ps", "pa", "lp", "llp", "co", "corp", "and", "of"})
OUT_PHRASES = (
    "out-of-network",
    "out of network",
    "not in-network",
    "not in network",
    "not in your network",
    "not in-network for your plan",
    "outside your network",
    "non-participating",
    "nonparticipating",
    "not participating",
    "does not accept your plan",
    "doesn't accept your plan",
    "not accepting your plan",
)
IN_PHRASES = (
    "in-network",
    "in network",
    "in your network",
    "participating provider",
    "accepts your plan",
)
HEDGE_PHRASES = ("check", "verify", "confirm", "may", "might", "call", "whether", "unknown", "unverified", "pending")
MAX_PAGES = 5
CARD_LIMIT = 600


def norm(name: str) -> str:
    return " ".join(name.lower().split())


def words(name: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", name.lower()) if word]


def person_words(name: str) -> list[str]:
    return [word for word in words(name) if word not in TITLES]


def family_name(provider: str) -> str:
    head, _, tail = provider.partition(",")
    last_first = bool(person_words(tail)) and bool(person_words(head))
    found = person_words(head if last_first else provider)
    if last_first or not found:
        return " ".join(found)
    start = len(found) - 1
    while start > 1 and found[start - 1] in PARTICLES:
        start -= 1
    return " ".join(found[start:])


def same_person(provider: str, candidate: list[str]) -> bool:
    wanted = person_words(provider)
    if not wanted:
        return False
    have = set(candidate)
    for word in wanted:
        if len(word) == 1:
            if not any(other.startswith(word) for other in have):
                return False
        elif word not in have:
            return False
    return True


def same_organization(provider: str, candidate: str) -> bool:
    wanted = {word for word in words(provider) if word not in FILLER}
    have = {word for word in words(candidate) if word not in FILLER}
    return bool(wanted) and wanted == have


@dataclass(frozen=True)
class Page:
    url: str
    content_type: str
    body: str


Fetch = Callable[[str], Page]


class PageMissing(OSError):
    pass


def http_fetch(url: str) -> Page:
    request = urllib.request.Request(url, headers={"Accept": ACCEPT, "User-Agent": "medbot"})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = cast(bytes, response.read())
        content_type = str(response.headers.get("Content-Type") or "")
    return Page(url, content_type, raw.decode("utf-8", errors="replace"))


@dataclass(frozen=True)
class RecordedPages:
    path: Path

    def __call__(self, url: str) -> Page:
        for row in read_jsonl(self.path):
            if str(row.get("url")) == url:
                body = row.get("body")
                text = body if isinstance(body, str) else json.dumps(row.get("json"))
                return Page(url, str(row.get("content_type", "")), text)
        raise PageMissing(f"no recorded page for {url}")


def as_json(page: Page) -> Any:
    try:
        return json.loads(page.body)
    except ValueError:
        return None


def pick(rows: list[Json], directory_url: str, provider: str) -> Network:
    for row in rows:
        same_directory = str(row.get("directory_url", directory_url)) == directory_url
        if same_directory and norm(str(row.get("provider", ""))) == norm(provider):
            if row.get("network") == "in_network":
                return "in_network"
            if row.get("network") == "out_of_network":
                return "out_of_network"
    return "unknown"


def fhir_base(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    segments = [segment for segment in parts.path.split("/") if segment]
    if segments and segments[-1] in FHIR_TYPES:
        segments = segments[:-1]
    elif len(segments) >= 2 and segments[-2] in FHIR_TYPES:
        segments = segments[:-2]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/" + "/".join(segments), "", "")).rstrip("/")


def is_fhir(body: Any) -> bool:
    return isinstance(body, dict) and "resourceType" in body


def items(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def obj(value: Any) -> Json:
    return cast(Json, value) if isinstance(value, dict) else {}


def ref_id(reference: Json) -> str:
    return str(reference.get("reference", "")).rstrip("/").split("/")[-1]


def name_words(resource: Json) -> list[str]:
    found: list[str] = []
    for name in items(resource.get("name")):
        entry = obj(name)
        found += words(str(entry.get("text", "")))
        found += words(str(entry.get("family", "")))
        for given in items(entry.get("given")):
            found += words(str(given))
    return found


def labels(reference: Json) -> set[str]:
    identifier = obj(reference.get("identifier"))
    found = {norm(str(reference.get("display", ""))), norm(str(identifier.get("value", "")))}
    found.add(norm(ref_id(reference)))
    found.add(norm(str(reference.get("reference", ""))))
    return {label.replace("_", " ") for label in found if label}


def resource_labels(resource: Json) -> set[str]:
    found = {norm(str(resource.get("name", ""))), norm(str(resource.get("id", "")))}
    for identifier in items(resource.get("identifier")):
        found.add(norm(str(obj(identifier).get("value", ""))))
    for alias in items(resource.get("alias")):
        found.add(norm(str(alias)))
    return {label.replace("_", " ") for label in found if label}


def current(resource: Json, today: date) -> bool:
    if resource.get("active") is False:
        return False
    period = obj(resource.get("period"))
    end = str(period.get("end", ""))[:10]
    start = str(period.get("start", ""))[:10]
    return not (end and end < today.isoformat()) and not (start and start > today.isoformat())


def network_refs(resource: Json) -> list[Json]:
    found = [obj(network) for network in items(resource.get("network"))]
    for extension in items(resource.get("extension")):
        entry = obj(extension)
        if str(entry.get("url", "")).endswith("network-reference"):
            found.append(obj(entry.get("valueReference")))
    return [reference for reference in found if reference]


@dataclass
class Fhir:
    fetch: Fetch
    base: str
    resources: dict[str, Json] = field(default_factory=lambda: {})

    def bundle(self, url: str) -> Iterator[Json]:
        next_url: str | None = url
        for _ in range(MAX_PAGES):
            if next_url is None:
                return
            body = obj(as_json(self.fetch(next_url)))
            if body.get("resourceType") != "Bundle":
                return
            for entry in items(body.get("entry")):
                resource = obj(obj(entry).get("resource"))
                if resource:
                    self.resources[f"{resource.get('resourceType')}/{resource.get('id')}"] = resource
                    yield resource
            next_url = None
            for link in items(body.get("link")):
                if obj(link).get("relation") == "next":
                    next_url = str(obj(link).get("url"))

    def resource(self, kind: str, ident: str) -> Json:
        key = f"{kind}/{ident}"
        if key not in self.resources:
            try:
                self.resources[key] = obj(as_json(self.fetch(f"{self.base}/{key}")))
            except OSError:
                self.resources[key] = {}
        return self.resources[key]

    def search(self, path: str, **params: str) -> list[Json]:
        return list(self.bundle(f"{self.base}/{path}?{urllib.parse.urlencode(params)}"))

    def lookup(self, path: str, **params: str) -> list[Json]:
        try:
            return self.search(path, **params)
        except OSError:
            return []

    def network_ids(self, plan_networks: tuple[str, ...]) -> set[str]:
        found: set[str] = set()
        for wanted in plan_networks:
            label = norm(wanted).replace("_", " ")
            hits = self.lookup("Organization", name=wanted) + self.lookup("Organization", identifier=wanted)
            found |= {str(hit.get("id")) for hit in hits if label in resource_labels(hit)}
        return found

    def practitioner_roles(self, provider: str) -> dict[str, list[Json]]:
        family = family_name(provider)
        if not family:
            return {}
        roles = self.search(
            "PractitionerRole",
            **{"practitioner.name": family, "_include": "PractitionerRole:practitioner", "_count": "100"},
        )
        people: dict[str, list[Json]] = {}
        for role in roles:
            if role.get("resourceType") != "PractitionerRole":
                continue
            ident = ref_id(obj(role.get("practitioner")))
            person = self.resource("Practitioner", ident) if ident else {}
            if person and same_person(provider, name_words(person)):
                people.setdefault(npi(person) or ident, []).append(role)
        return people

    def affiliations(self, provider: str) -> dict[str, list[Json]]:
        found = self.search(
            "OrganizationAffiliation",
            **{
                "participating-organization.name": provider,
                "_include": "OrganizationAffiliation:participating-organization",
                "_count": "100",
            },
        )
        groups: dict[str, list[Json]] = {}
        for affiliation in found:
            if affiliation.get("resourceType") != "OrganizationAffiliation":
                continue
            ident = ref_id(obj(affiliation.get("participatingOrganization")))
            organization = self.resource("Organization", ident) if ident else {}
            if same_organization(provider, str(organization.get("name", ""))):
                groups.setdefault(ident, []).append(affiliation)
        return groups


def npi(resource: Json) -> str:
    for identifier in items(resource.get("identifier")):
        entry = obj(identifier)
        if str(entry.get("system", "")).endswith("us-npi"):
            return str(entry.get("value", ""))
    return ""


def verdict(roles: list[Json], plan_labels: set[str], network_ids: set[str], today: date) -> Network:
    live = [role for role in roles if current(role, today)]
    refs = [reference for role in live for reference in network_refs(role)]
    if not refs:
        return "unknown"
    if any(ref_id(reference) in network_ids or labels(reference) & plan_labels for reference in refs):
        return "in_network"
    return "out_of_network" if network_ids else "unknown"


def fhir_network(fetch: Fetch, base: str, provider: str, plan_networks: tuple[str, ...], today: date) -> Network:
    if not plan_networks:
        return "unknown"
    reader = Fhir(fetch, base)
    groups = reader.practitioner_roles(provider) or reader.affiliations(provider)
    if not groups:
        return "unknown"
    plan_labels = {norm(wanted).replace("_", " ") for wanted in plan_networks}
    refs = [reference for roles in groups.values() for role in roles for reference in network_refs(role)]
    inline = {ref_id(reference) for reference in refs if labels(reference) & plan_labels}
    network_ids = inline | reader.network_ids(plan_networks)
    found: set[Network] = {verdict(roles, plan_labels, network_ids, today) for roles in groups.values()}
    return found.pop() if len(found) == 1 else "unknown"


@dataclass
class Element:
    tag: str
    signature: str
    parts: list["Element | str"] = field(default_factory=lambda: [])

    def text(self) -> str:
        return " ".join(part if isinstance(part, str) else part.text() for part in self.parts)

    def fragments(self) -> list[str]:
        found: list[str] = []
        for part in self.parts:
            found += [part] if isinstance(part, str) else part.fragments()
        return found

    def walk(self) -> Iterator["Element"]:
        yield self
        for part in self.parts:
            if isinstance(part, Element):
                yield from part.walk()


PAGE_TAGS = frozenset({"root", "html", "body", "main"})
LIST_TAGS = frozenset({"ul", "ol", "table", "tbody", "thead", "dl"})
VOID = frozenset({"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "wbr"})
SKIP = frozenset({"script", "style", "head", "template", "noscript", "svg"})


class Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("root", "root")
        self.stack = [self.root]
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP:
            self.skipping += 1
            return
        if tag in VOID or self.skipping:
            return
        classes = " ".join(sorted((dict(attrs).get("class") or "").split()))
        element = Element(tag, f"{tag}.{classes}")
        self.stack[-1].parts.append(element)
        self.stack.append(element)

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP:
            self.skipping = max(0, self.skipping - 1)
            return
        if self.skipping:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if not self.skipping and data.strip():
            self.stack[-1].parts.append(data)


def flat(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").replace("\u2019", "'").replace("\u2011", "-").lower().split())


def says(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z-]){re.escape(phrase)}(?![a-z])", text) is not None


def network_words(fragments: list[str]) -> Network | None:
    status: set[Network] = set()
    for fragment in fragments:
        for sentence in re.split(r"(?<=[.!?])\s+", flat(fragment)):
            rest = sentence
            out = False
            for phrase in OUT_PHRASES:
                if says(rest, phrase):
                    out = True
                    rest = re.sub(rf"(?<![a-z-]){re.escape(phrase)}(?![a-z])", " ", rest)
            within = any(says(rest, phrase) for phrase in IN_PHRASES)
            if not (out or within):
                continue
            if sentence.rstrip().endswith("?") or any(says(sentence, hedge) for hedge in HEDGE_PHRASES):
                return "unknown"
            if out:
                status.add("out_of_network")
            if within:
                status.add("in_network")
    if len(status) == 1:
        return status.pop()
    return "unknown" if status else None


def names_provider(text: str, provider: str) -> bool:
    found = words(text)
    return same_person(provider, found) or same_organization_in(provider, found)


def same_organization_in(provider: str, found: list[str]) -> bool:
    wanted = [word for word in words(provider) if word not in FILLER]
    joined = " " + " ".join(found) + " "
    return bool(wanted) and f" {' '.join(wanted)} " in joined


def child_holding(element: Element, test: Callable[[Element | str], bool]) -> Element | str | None:
    for part in element.parts:
        if test(part):
            return part
    return None


def fragments_of(part: Element | str) -> list[str]:
    return [part] if isinstance(part, str) else part.fragments()


def repeats(element: Element) -> bool:
    if element.tag in LIST_TAGS:
        return True
    cards = [part.signature for part in element.parts if isinstance(part, Element) and len(part.parts) >= 2]
    return len(cards) != len(set(cards))


def html_network(body: str, provider: str) -> Network:
    tree = Tree()
    tree.feed(body)
    best: Element | None = None
    for element in tree.root.walk():
        if element.tag in PAGE_TAGS:
            continue
        text = flat(element.text())
        if len(text) > CARD_LIMIT or not names_provider(text, provider):
            continue
        if network_words(element.fragments()) is None:
            continue
        if best is None or len(text) < len(flat(best.text())):
            best = element
    if best is None:
        return "unknown"
    holder = child_holding(best, lambda part: names_provider(flat(" ".join(fragments_of(part))), provider))
    badge = child_holding(best, lambda part: network_words(fragments_of(part)) is not None)
    if (
        isinstance(holder, Element)
        and isinstance(badge, Element)
        and holder is not badge
        and (holder.signature == badge.signature or repeats(holder))
    ):
        return "unknown"
    return network_words(best.fragments()) or "unknown"


def capability(fetch: Fetch, base: str) -> bool:
    try:
        return obj(as_json(fetch(base + "/metadata"))).get("resourceType") == "CapabilityStatement"
    except OSError:
        return False


def read_network(
    fetch: Fetch, directory_url: str, provider: str, plan_networks: tuple[str, ...], today: date
) -> Network:
    base = fhir_base(directory_url)
    if base != directory_url.split("?")[0].split("#")[0].rstrip("/"):
        return fhir_network(fetch, base, provider, plan_networks, today)
    try:
        page = fetch(directory_url)
    except OSError:
        if capability(fetch, base):
            return fhir_network(fetch, base, provider, plan_networks, today)
        raise
    body = as_json(page)
    if is_fhir(body) or capability(fetch, base):
        return fhir_network(fetch, base, provider, plan_networks, today)
    if body is not None:
        rows = items(body) if isinstance(body, list) else items(obj(body).get("providers"))
        return pick([obj(row) for row in rows], directory_url, provider)
    return html_network(page.body, provider)


class Directory(Protocol):
    def network(self, directory_url: str, provider: str) -> Network: ...


@dataclass(frozen=True)
class RecordedDirectory:
    path: Path

    def network(self, directory_url: str, provider: str) -> Network:
        return pick(read_jsonl(self.path), directory_url, provider)


@dataclass(frozen=True)
class PublicDirectory:
    networks: tuple[str, ...] = ()
    fetch: Fetch = http_fetch
    today: date = field(default_factory=date.today)

    def network(self, directory_url: str, provider: str) -> Network:
        return read_network(self.fetch, directory_url, provider, self.networks, self.today)
