from dataclasses import dataclass


@dataclass(frozen=True)
class EvalCase:
    id: str
    merchant: str
    category: str | None
    document: str
    expected: str


CASES: list[EvalCase] = [
    EvalCase("elig-001", "BRIGHT SMILE DENT", "dental", "Service: periodic cleaning", "eligible"),
    EvalCase("elig-002", "ELM ST PRIMARY", "medical", "Service: annual physical", "eligible"),
    EvalCase("elig-003", "CLEAR VIEW OPTOMETRY", "vision", "Service: eye exam and prescription lenses", "eligible"),
    EvalCase("elig-004", "CVS PHARMACY 0042", None, "Rx 0099 amoxicillin", "eligible"),
    EvalCase("elig-005", "WALGREENS 1234", None, "Rx 1234 lisinopril", "eligible"),
    EvalCase("elig-006", "CITY PHYSICAL THERAPY", "medical", "Service: physical therapy session", "eligible"),
    EvalCase("elig-007", "CALM MIND COUNSELING", "mental_health", "Service: psychotherapy, 50 minutes", "eligible"),
    EvalCase("elig-008", "QUEST LAB SERVICES", "lab", "Service: lipid panel blood test", "eligible"),
    EvalCase("elig-009", "BRIGHT SMILE DENT", "dental", "Service: crown, tooth 14", "eligible"),
    EvalCase("elig-010", "ELM ST PRIMARY", "medical", "Service: flu vaccine", "eligible"),
    EvalCase("inel-001", "GLOW AESTH", "cosmetic", "Service: cosmetic botox treatment", "ineligible"),
    EvalCase("inel-002", "BRIGHT SMILE DENT", "dental", "Service: teeth whitening", "ineligible"),
    EvalCase("inel-003", "IRONWORKS GYM", "fitness", "Monthly gym membership", "ineligible"),
    EvalCase("inel-004", "ELM ST PRIMARY", "medical", "Late payment fee", "ineligible"),
    EvalCase("inel-005", "CVS PHARMACY 0042", None, "Vitamins and general health supplements", "ineligible"),
    EvalCase("inel-006", "GLOW AESTH", "cosmetic", "Service: laser hair removal", "ineligible"),
    EvalCase("inel-007", "ELM ST PRIMARY", "medical", "Missed appointment fee", "ineligible"),
    EvalCase("need-001", "TARGET 0101", None, "Order total", "needs_user"),
    EvalCase("need-002", "AMAZON MKTP", None, "Order of 3 items", "needs_user"),
    EvalCase("need-003", "SUNRISE WELLNESS", None, "Visit", "needs_user"),
]
