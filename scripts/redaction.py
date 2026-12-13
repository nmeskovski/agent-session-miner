from __future__ import annotations

import re
from pathlib import Path

REDACTED = "[REDACTED_SECRET]"
STRIPPED_BLOB = "[BASE64_BLOB_STRIPPED]"

SECRET_VALUES = re.compile(
    r"""
    -----BEGIN[ ][A-Z ]*PRIVATE[ ]KEY-----.*?(?:-----END[ ][A-Z ]*PRIVATE[ ]KEY-----|\Z)
    | \beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]+)?
    | \b(?:sk|pk|rk)-(?:[a-z]+-)*[A-Za-z0-9_-]{20,}
    | \b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}
    | \bgithub_pat_[A-Za-z0-9_]{20,}
    | \bglpat-[A-Za-z0-9_-]{16,}
    | \bxai-[A-Za-z0-9]{20,}
    | \bxox[abprs]-[A-Za-z0-9-]{10,}
    | \bhf_[A-Za-z0-9]{20,}
    | \bapify_api_[A-Za-z0-9]{20,}
    | \bAIza[A-Za-z0-9_-]{30,}
    | \b(?:AKIA|ASIA)[A-Z0-9]{16}\b
    | \bya29\.[A-Za-z0-9_-]{20,}
    | \b[A-Z]{2}\d{2}(?:[ ]?\d{4}){3,7}(?:[ ]?\d{1,4})?\b
    | \b\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}\b
    """,
    re.VERBOSE | re.DOTALL,
)
BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{16,}")
URL_CREDENTIALS = re.compile(r"(://[^/\s:@]+:)[^@\s/]+(?=@)")
URL_PARAMETER = re.compile(r"(?i)([?&](?:api[-_]?key|token|access_token|key|sig|secret)=)[^&\s\"'\\]{8,}")
ASSIGNED_SECRET = re.compile(
    r"""(?ix)
    (\b[\w-]*(?:api[-_]?key|[a-z0-9]_key|secret|token|passw(?:or)?d|passwort|credential)[\w-]*
    ["'\\]*\s*[:=]\s*["'\\]*)
    (?=[^\s"'\\,;&]*\d)
    ([A-Za-z0-9_\-+/=.!@\#$%^*]{10,})
    """
)
PERSONAL_NUMBER = re.compile(
    r"""(?ix)
    (\b(?:social[ ]security|sozialversicherungs?|SSN|SVNR|SV-Nr)(?:[ -]?(?:number|nummer|no|nr))?\.?
    (?:[ ]is)?["'\\]*\s*[:=]?\s*["'\\]*)
    \d(?:[ /.-]?\d){8,11}\b
    """
)
BASE64_BLOB = re.compile(r"(?:data:[\w/+.-]+;base64,)?[A-Za-z0-9+/]{400,}={0,2}")


def scrub(text: str) -> str:
    text = text.replace(str(Path.home()), "~")
    text = BASE64_BLOB.sub(STRIPPED_BLOB, text)
    text = SECRET_VALUES.sub(REDACTED, text)
    text = BEARER.sub(rf"\1{REDACTED}", text)
    text = URL_CREDENTIALS.sub(rf"\1{REDACTED}", text)
    text = URL_PARAMETER.sub(rf"\1{REDACTED}", text)
    text = PERSONAL_NUMBER.sub(rf"\1{REDACTED}", text)
    return ASSIGNED_SECRET.sub(rf"\1{REDACTED}", text)
