"""De-identification for LLM calls (1.16): mask identifiers and names with tokens before the text is
sent, put the real values back into what comes out. One `Redactor` shares one token map across every
text of a pass. Dates are deliberately left in: extraction needs them.

Masked: names, phone, email, SSN, card, account and record numbers, street address, ZIP, links.
Patterns ported from RMS `deidentify.js`. This reduces what is sent; it is not anonymisation.
"""

import re
from collections.abc import Callable
from typing import Any

from .names import find_names, is_ordinary_word


def _luhn(value: str) -> bool:
    digits = [int(c) for c in value if c.isdigit()]
    return sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits))) % 10 == 0


# (category, pattern, accept). Order matters: links and emails first, cards before phone numbers.
_PATTERNS: list[tuple[str, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("URL", re.compile(r"\b(?:https?://|www\.)[^\s<>\"'`]*[^\s<>\"'`.,;:!?)\]}]", re.I), None),
    (
        "EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+-]{1,254}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,}\b"),
        None,
    ),
    ("CARD", re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), _luhn),
    ("SSN", re.compile(r"\b\d{3}[-\s]*\d{2}[-\s]*\d{4}\b"), None),
    ("PHONE", re.compile(r"(?:\+?1[-.\s]*)?(?:\(\d{3}\)|\b\d{3})[-.\s]*\d{3}[-.\s]*\d{4}\b"), None),
    ("PHONE", re.compile(r"\+\d{1,3}(?:[-.\s]?\d{2,5}){2,4}\b"), None),
    ("PHONE", re.compile(r"(?<![\d-])\d{3}[-.]\d{4}(?![\d-])"), None),
    (
        "ADDR",
        re.compile(
            r"\b\d{1,6}\s+(?:\d{1,3}(?:st|nd|rd|th)|[A-Z][A-Za-z0-9.'-]*)"
            r"(?:\s+(?:\d{1,3}(?:st|nd|rd|th)|[A-Z][A-Za-z0-9.'-]*)){0,3}\s+"
            r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Place|Pl|Way|Circle|Cir"
            r"|Terrace|Ter|Close|Trail|Trl)\b(?:\s+(?:Apt|Unit|Suite|Ste)\s*\w+)?"
        ),
        None,
    ),
    (
        "RECORDNO",
        re.compile(
            r"\b(?:MRN|Medical Record(?: Number| No)?|Account(?: Number| No)?|Acct|License(?: Number| No)?"
            r"|Certificate(?: Number| No)?)[\s#:.-]+(?=[A-Za-z-]{0,19}\d)[A-Za-z0-9-]{4,20}\b",
            re.I,
        ),
        None,
    ),
    ("ZIP", re.compile(r"(?<![$£€\d,.])\b\d{5}(?:-\d{4})?\b(?![,.]\d)"), None),
]

# The backup scan: looser shapes, run over the already-masked text. Anything it finds was missed.
_BACKUP = (
    re.compile(r"(?<!\d)\d{3}\D{0,3}\d{2}\D{0,3}\d{4}(?!\d)"),
    re.compile(r"(?<!\d)(?:\d[\s().-]{0,3}){9,}\d"),
    re.compile(r"\b\d{1,6}\s+\w+(?:\s+\w+)?\s+(?:street|avenue|road|boulevard|lane|drive)\b", re.I),
)

_TOKEN = re.compile(r"<<[A-Z]+_\d+>>")
# Also a token a model wrote with one bracket or none of its padding.
_LOOSE_TOKEN = re.compile(r"<{1,2}\s*([A-Z]+_\d+)\s*>{1,2}")


class Redactor:
    def __init__(
        self, own_name: str | None = None, own_emails: list[str] | None = None, nicknames: str | None = None
    ) -> None:
        self.tokens: dict[str, str] = {}  # token -> real value
        self._by_value: dict[tuple[str, str], str] = {}
        self._restored: set[str] = set()
        self.own_tokens: list[str] = []
        parts = [part for part in (own_name or "").split() if len(part) > 1]
        # `nicknames` is what the person typed, comma-separated: "Tola, TJ".
        others = [name.strip() for name in (nicknames or "").split(",") if len(name.strip()) > 1]
        self._own = list(dict.fromkeys(name for name in [" ".join(parts), *parts, *others] if name))
        self._own_values = {v.lower() for v in [*self._own, *(own_emails or [])] if v}
        for value in self._own:
            self.own_tokens.append(self._token("PERSON", value))

    def _token(self, category: str, value: str) -> str:
        key = (category, value)
        if key not in self._by_value:
            token = f"<<{category}_{sum(1 for c, _ in self._by_value if c == category) + 1}>>"
            self._by_value[key] = token
            self.tokens[token] = value
        return self._by_value[key]

    def _replace_word(self, text: str, value: str) -> str:
        """Every whole-word, any-case occurrence of a known name; each spelling keeps its own token so
        it is put back exactly as written."""
        flags, wanted = int(re.I), re.escape(value)
        if is_ordinary_word(value):  # "Will" the person, not "will" the verb
            flags, wanted = 0, f"(?:{re.escape(value.title())}|{re.escape(value.upper())})"
        pattern = re.compile(rf"(?<![\w<]){wanted}(?![\w>])", flags)
        return pattern.sub(lambda m: self._token("PERSON", m[0]), text)

    def _mask(self, text: str, category: str, pattern: re.Pattern[str], accept: Callable[[str], bool] | None) -> str:
        return pattern.sub(lambda m: self._token(category, m[0]) if accept is None or accept(m[0]) else m[0], text)

    def redact(self, text: str) -> str:
        for category, pattern, accept in _PATTERNS:
            text = self._mask(text, category, pattern, accept)
        for value in self._own:
            text = self._replace_word(text, value)
        for start, end in reversed(find_names(text)):
            value = text[start:end]
            if not _TOKEN.search(value):
                text = text[:start] + self._token("PERSON", value) + text[end:]
        # Sweep: a name found once is masked everywhere, including lowercase and on its own.
        for (category, value), _ in list(self._by_value.items()):
            if category != "PERSON":
                continue
            for part in (value, *value.split()):
                if len(part) > 2 and not is_ordinary_word(part):
                    text = self._replace_word(text, part)
        # Every spelling of the user's name, and their addresses, are the user.
        for token, value in self.tokens.items():
            if value.lower() in self._own_values and token not in self.own_tokens:
                self.own_tokens.append(token)
        return text

    def restore(self, text: str) -> str:
        """Real values back in; a token the model made up is removed."""

        def real(match: re.Match[str]) -> str:
            token = f"<<{match[1]}>>"
            if token not in self.tokens:
                return ""
            self._restored.add(token)
            return self.tokens[token]

        return _LOOSE_TOKEN.sub(real, text)

    def restore_deep(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.restore(value)
        if isinstance(value, list):
            return [self.restore_deep(item) for item in value]
        if isinstance(value, dict):
            return {key: self.restore_deep(item) for key, item in value.items()}
        return value

    # -------------- audit metadata (never values) --------------
    def categories(self, masked: str) -> dict[str, int]:
        """How many distinct values of each category are masked in this text."""
        counts: dict[str, int] = {}
        for token in set(_TOKEN.findall(masked)):
            category = token[2:].rsplit("_", 1)[0]
            counts[category] = counts.get(category, 0) + 1
        return counts

    def restored_labels(self) -> list[str]:
        """Labels put back since the last call: one Redactor can span several model calls."""
        labels = sorted(token.strip("<>") for token in self._restored)
        self._restored.clear()
        return labels


def backup_scan(masked: str) -> int:
    """How many phone-, SSN- or address-shaped strings are still in the masked text."""
    stripped = _TOKEN.sub(" ", masked)
    return sum(len(pattern.findall(stripped)) for pattern in _BACKUP)
