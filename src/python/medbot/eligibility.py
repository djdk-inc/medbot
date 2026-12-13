import re

from medbot.sources import PROCESSOR_PREFIX

ELIGIBLE_CATEGORIES = frozenset({"dental", "medical", "vision", "pharmacy", "mental_health", "lab", "hearing"})
INELIGIBLE_CATEGORIES = frozenset({"cosmetic", "fitness", "spa"})
MEDICAL_MERCHANT = re.compile(
    r"PHARMACY|\bCVS\b|WALGREENS|RITE ?AID|\bRX\b|DENT|MEDICAL|CLINIC|HOSPITAL|OPTOM|OPTICAL|VISION|"
    r"\bLABS?\b|URGENT ?CARE|PHYSICAL THERAPY|COUNSEL|DERMATOLOG|PEDIATR|ORTHO|CHIRO|RADIOLOG|HEALTH SYSTEM|"
    r"\b(?:DDS|DMD|MD|OD|DPM|DO)\b|^\s*DR\b",
)
PHARMACY_MERCHANT = re.compile(r"PHARMACY|\bCVS\b|WALGREENS|RITE ?AID|\bRX\b")
LAB_MERCHANT = re.compile(r"LAB ?CORP|QUEST DIAG|LABORATOR|PATHOLOG|\bLABS?\b|DIAGNOSTIC LAB")
HEARING_MERCHANT = re.compile(
    r"HEARING|AUDIOLOG|MIRACLE.?EAR|BELTONE|AMPLIFON|HEAR ?USA|STARKEY|OTICON|PHONAK|SIGNIA|WIDEX|\bRESOUND\b"
)
REFUND_MERCHANT = re.compile(r"\b(?:REFUND|CREDIT|RETURN|REVERSAL|CHARGEBACK)\b")
INELIGIBLE_SERVICE = re.compile(
    r"cosmetic|whitening|botox|hair removal|gym|membership|late (?:payment )?fee|missed appointment|"
    r"no[- ]show fee|vitamin|supplement|spa treatment",
    re.IGNORECASE,
)


def bare(merchant: str) -> str:
    return PROCESSOR_PREFIX.sub("", merchant).upper()


def looks_medical(merchant: str) -> bool:
    return MEDICAL_MERCHANT.search(bare(merchant)) is not None or category_for(merchant, None) is not None


def is_refund(merchant: str, amount_cents: int) -> bool:
    return amount_cents < 0 or REFUND_MERCHANT.search(bare(merchant)) is not None


def category_for(merchant: str, provider_category: str | None) -> str | None:
    if provider_category is not None:
        return provider_category
    name = bare(merchant)
    for category, pattern in (("pharmacy", PHARMACY_MERCHANT), ("lab", LAB_MERCHANT), ("hearing", HEARING_MERCHANT)):
        if pattern.search(name):
            return category
    return None


def classify(merchant: str, provider_category: str | None) -> str:
    category = category_for(merchant, provider_category)
    if category in INELIGIBLE_CATEGORIES:
        return "ineligible"
    if category in ELIGIBLE_CATEGORIES:
        return "eligible"
    return "needs_user"


def ineligible_services(text: str) -> list[str]:
    return sorted({found.group(0).lower() for found in INELIGIBLE_SERVICE.finditer(text)})


def final_class(merchant: str, provider_category: str | None, document: str) -> str:
    verdict = classify(merchant, provider_category)
    if verdict == "eligible" and ineligible_services(document):
        return "ineligible"
    return verdict
