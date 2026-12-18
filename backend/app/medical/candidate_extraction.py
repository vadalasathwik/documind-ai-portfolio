"""Conservative row-level candidates for clearly labelled synthetic lab text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from .extraction import ExtractedObservation

_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
_LABELLED = re.compile(r"^\s*(?P<label>[A-Za-z][A-Za-z0-9 /_()'-]{0,79})\s*:\s*(?P<body>.+?)\s*$")
_VALUE = re.compile(rf"(?P<cmp><=|>=|<|>)?\s*(?P<number>{_NUMBER})(?:\s+(?P<unit>[A-Za-zµμ%][A-Za-z0-9µμ%./^*-]*))?")
_RANGE = re.compile(rf"(?:reference\s+(?:interval|range)|ref(?:erence)?\.?\s*range)\s*[:=]?\s*(?P<range>(?:<=|>=|<|>)?\s*{_NUMBER}(?:\s*(?:-|–|to)\s*(?:<=|>=|<|>)?\s*{_NUMBER})?(?:\s+[A-Za-zµμ%][A-Za-z0-9µμ%./^*-]*)?)", re.I)
_PARENTHESIZED_INTERVAL = re.compile(rf"\(\s*(?P<range>(?:<=|>=|<|>)?\s*{_NUMBER}\s*(?:-|–|to)\s*(?:<=|>=|<|>)?\s*{_NUMBER}(?:\s+[A-Za-zµμ%][A-Za-z0-9µμ%./^*-]*)?)\s*\)", re.I)
_FLAG = re.compile(r"\b(HIGH|LOW|ABNORMAL|CRITICAL|NORMAL|POSITIVE|NEGATIVE)\b|\[([HL])\]", re.I)
_QUALITATIVE = {"negative", "positive", "detected", "not detected", "reactive", "non-reactive", "nonreactive", "present", "absent"}


@dataclass(frozen=True)
class Candidate:
    observation: ExtractedObservation
    source_span: str
    start: int
    end: int
    review_reason: str | None = None


def ambiguous_table_spans(text: str) -> tuple[str, ...]:
    """Return flattened table rows with numeric cells but no reliable label/value pairing."""
    ambiguous: list[str] = []
    for line in text.splitlines():
        if line.count("|") < 2:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and any(re.search(rf"^{_NUMBER}(?:\s|$)", cell) for cell in cells):
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9 /_()'-]{0,79}", cells[0]):
                ambiguous.append(line.strip())
    return tuple(ambiguous)


def _state_range(text: str) -> tuple[str, Decimal | None, Decimal | None, str | None, str | None]:
    match = _RANGE.search(text)
    if not match:
        match = _PARENTHESIZED_INTERVAL.search(text)
    if not match:
        return "missing", None, None, None, None
    original = match.group("range").strip().rstrip(".,;")
    pair = re.match(rf"\s*(?:<=|>=|<|>)?\s*({_NUMBER})\s*(?:-|–|to)\s*(?:<=|>=|<|>)?\s*({_NUMBER})", original, re.I)
    single = re.match(rf"\s*(<=|>=|<|>)?\s*({_NUMBER})", original)
    nums = list(pair.groups()) if pair else ([single.group(2)] if single else [])
    if not nums:
        return "ambiguous", None, None, original, None
    try:
        low = Decimal(nums[0]) if len(nums) > 1 or original.lstrip().startswith(">") else None
        high = Decimal(nums[-1]) if len(nums) > 1 or original.lstrip().startswith("<") else None
        if len(nums) == 1:
            if original.startswith(("<", "<=")): high = Decimal(nums[0])
            elif original.startswith((">", ">=")): low = Decimal(nums[0])
            else: return "ambiguous", None, None, original, None
        unit = re.search(r"[A-Za-zµμ%][A-Za-z0-9µμ%./^*-]*(?:\s+[A-Za-z]+)*$", original)
        return "present", low, high, original, unit.group(0) if unit else None
    except Exception:
        return "ambiguous", None, None, original, None


def extract_candidates(text: str, *, source_ref: str, page_number: int | None = None,
                       section_heading: str | None = None, table_heading: str | None = None) -> tuple[Candidate, ...]:
    """Parse one explicit label/result row at a time; ambiguous rows are omitted."""
    candidates: list[Candidate] = []
    offset = 0
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        start = offset
        offset += len(raw_line)
        if not line.strip() or line.lstrip().startswith(("#", "-", "*")):
            continue
        # A flattened row with multiple labels/values cannot establish column association.
        if line.count("|") >= 2:
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if (len(cells) < 2 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 /_()'-]{0,79}", cells[0])
                or not re.fullmatch(rf"(?:{_NUMBER}|<\s*{_NUMBER}|>\s*{_NUMBER})\s*.*", cells[1])):
                continue
            label, body = cells[0], cells[1]
            row = line
        else:
            match = _LABELLED.match(line)
            if not match:
                continue
            label, body, row = match.group("label").strip(), match.group("body").strip(), line
        if label.casefold() == "value":
            continue
        if re.search(r"\b(date|collected|identifier|id|accession|record|reference interval|reference range)\b", label, re.I):
            continue
        # Split label/result association is accepted only when one leading result is explicit.
        result = _VALUE.match(body)
        if result:
            value = Decimal(result.group("number"))
            unit = result.group("unit").rstrip(".,;") if result.group("unit") else None
            tail = body[result.end():]
            range_state, lower, upper, range_text, range_unit = _state_range(tail)
            flag_matches = list(_FLAG.finditer(tail))
            flag = flag_matches[0].group(0) if len(flag_matches) == 1 else None
            flag_meanings = {"H": "high", "L": "low", "HIGH": "high", "LOW": "low", "ABNORMAL": "abnormal", "CRITICAL": "critical", "NORMAL": "normal", "POSITIVE": "positive", "NEGATIVE": "negative"}
            unit_state = "present" if unit else "missing"
            range_prefix = (range_text or "").lstrip()
            observation = ExtractedObservation(
                source_ref=source_ref, analyte_name=label, result_kind="numeric", result_state="present",
                original_measurement_text=result.group(0).strip(), numeric_value=value, unit_state=unit_state,
                unit_text=unit, range_state=range_state, range_lower=lower, range_upper=upper,
                lower_inclusive=not range_prefix.startswith(">") or range_prefix.startswith(">="),
                upper_inclusive=not range_prefix.startswith("<") or range_prefix.startswith("<="),
                range_text=range_text, range_unit_state="present" if range_unit else ("missing" if range_state == "present" else "missing"),
                range_unit_text=range_unit, reported_flag_label=flag,
                reported_flag_meaning=flag_meanings.get(flag.upper()) if flag else None,
                evidence_quote=row.strip(),
            )
            candidates.append(Candidate(observation, row.strip(), start, start + len(line),
                                        "conflicting_flags" if len(flag_matches) > 1 else None))
            continue
        # Qualitative candidates require a finite explicit term immediately after the label.
        term_match = re.match(r"\s*(not\s+detected|non[- ]?reactive|not\s+present|negative|positive|detected|reactive|present|absent)\b", body, re.I)
        if term_match and term_match.group(1).casefold() in _QUALITATIVE:
            term = term_match.group(1)
            observation = ExtractedObservation(
                source_ref=source_ref, analyte_name=label, result_kind="qualitative", result_state="present",
                original_measurement_text=term, qualitative_term=term, unit_state="missing", range_state="missing",
                range_unit_state="missing", evidence_quote=row.strip())
            candidates.append(Candidate(observation, row.strip(), start, start + len(line)))
    return tuple(candidates)
