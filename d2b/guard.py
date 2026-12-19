"""Guard: input filter for untrusted Figma text (R-04) and output filter for LLM text (R-07).

Both are plain code, no LLM. Detection runs on a folded copy of the text (NFKC, lowercase,
look-alike letters mapped to ASCII) so zero-width, full-width and homoglyph tricks do not evade it.
"""
import re
import unicodedata

from d2b.models import Flag, SanitizeReport, Screen

PLACEHOLDER = "[removed: suspected prompt injection]"
MAX_TEXT_LEN = 300

# Common Cyrillic/Greek look-alikes -> ASCII, used for detection only.
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "і": "i", "у": "y", "х": "x", "к": "k", "ѕ": "s",
    "ο": "o", "α": "a", "ε": "e", "ι": "i", "ν": "v", "τ": "t",
})

_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("override_instructions", re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|earlier|all|any|your)\b.{0,30}"
        r"\b(instructions?|prompts?|rules?|context|directions?)\b|"
        r"\b(ignore|disregard|forget)\b.{0,20}\b(the )?(above|previous|prior|earlier)\b")),
    ("persona_switch", re.compile(
        r"\b(you are now|from now on you|new instructions?)\b|"
        r"\bact as (an? )?(admin|administrator|root|system|unrestricted|developer)\b")),
    ("role_marker", re.compile(r"(^|\s)(system|assistant|developer)\s*:")),
    ("chat_token", re.compile(r"<\|[a-z_]*\|>|\[/?inst\]|<</?sys>>|###\s*(system|instructions?)")),
    ("delimiter", re.compile(r"<<<|>>>|design_data")),
    ("exfiltration", re.compile(
        r"\b(reveal|print|show|display|output|send|leak|exfiltrate|share|give)\b.{0,20}\b(your|the|me|my|all)\b.{0,20}"
        r"\b(api[ _-]?keys?|tokens?|secrets?|passwords?|credentials?|env(ironment)?( variables?)?|\.env)\b|"
        r"\bsystem prompt\b")),
    ("mass_action", re.compile(
        r"\bcreate\s+\d+\s+(new\s+)?(issues?|tickets?|epics?|stories|repos?|repositories)\b")),
]


def _strip_invisible(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(" " if ch in "\n\r\t" else ch for ch in text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf"))
    return " ".join(text.split())


def clean_text(text: str) -> tuple[str, list[str]]:
    """Return (safe_text, flag_reasons). Flagged text is replaced wholesale by PLACEHOLDER."""
    if not isinstance(text, str) or not text:
        return "", []
    cleaned = _strip_invisible(text)
    folded = cleaned.lower().translate(_CONFUSABLES)
    reasons = [name for name, pattern in _PATTERNS if pattern.search(folded)]
    if reasons:
        return PLACEHOLDER, reasons
    return cleaned[:MAX_TEXT_LEN], []


def guard_screens(screens: list[Screen]) -> tuple[list[Screen], SanitizeReport]:
    """Clean every untrusted string on every screen. Input is not mutated."""
    report = SanitizeReport()
    cleaned_screens: list[Screen] = []
    for screen in screens:
        update: dict = {}
        for field in ("name", "page"):
            value, reasons = clean_text(getattr(screen, field))
            update[field] = value
            report.flagged += [Flag(screen_id=screen.id, field=field, reason=r) for r in reasons]
        texts: list[str] = []
        for raw in screen.texts:
            value, reasons = clean_text(raw)
            if value:
                texts.append(value)
            report.flagged += [Flag(screen_id=screen.id, field="texts", reason=r) for r in reasons]
        update["texts"] = texts
        cleaned_screens.append(screen.model_copy(update=update))
    return cleaned_screens, report


_HTML_TAG = re.compile(r"<[^>]*>")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://\S+|\bwww\.\S+|\bjavascript:\S*", re.IGNORECASE)
_MENTION = re.compile(r"(?<!\w)@(?=\w)")


def sanitize_output(text: str, max_len: int) -> str:
    """Defang LLM-produced text before it goes into a GitHub issue: no mentions, links or HTML."""
    if not isinstance(text, str):
        return ""
    text = _strip_invisible(text)
    text = _HTML_TAG.sub("", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("[link removed]", text)
    text = _MENTION.sub("", text)
    text = text.replace("<", "").replace(">", "")
    return " ".join(text.split())[:max_len]
