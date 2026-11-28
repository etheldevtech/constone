"""
email_cleaner.py
Pre-processing: HTML -> text, remove quoted replies, signatures and disclaimers,
normalise whitespace and detect language (Chinese / English).
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head") and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(content: str) -> str:
    if not re.search(r"<[a-zA-Z/!][^>]*>", content or ""):
        return content or ""
    p = _TextExtractor()
    p.feed(content)
    return html.unescape("".join(p.parts))


# A line that starts a quoted previous message
_REPLY_MARKERS = [
    r"^On .{5,200}wrote:\s*$",
    r"^-{2,}\s*Original Message\s*-{2,}",
    r"^-{2,}\s*Forwarded message\s*-{2,}",
    r"^_{5,}\s*$",
    r"^From:\s.+$\n^(Sent|Date):\s",
    r"^寄件者[:：]",
    r"^發件人[:：]",
    r"^发件人[:：]",
    r"^在.{2,80}写道[:：]",
    r"^-----\s*原始郵件\s*-----",
]
_SIGNATURE_MARKERS = [
    r"^--\s*$",
    r"^(Best|Kind|Warm)?\s*regards,?\s*$",
    r"^Thanks( a lot| and regards)?[,!.]?\s*$",
    r"^Thank you[,!.]?\s*$",
    r"^Cheers,?\s*$",
    r"^Sincerely,?\s*$",
    r"^Sent from my (iPhone|iPad|Android|mobile).*$",
    r"^Get Outlook for .*$",
    r"^(謝謝|多謝|谢谢)[!！。,，]?\s*$",
    r"^(此致|祝好)\s*$",
]
_DISCLAIMER_MARKERS = [
    r"^(CONFIDENTIALITY|DISCLAIMER|IMPORTANT)[:\s]",
    r"^This (e-?mail|message)( and any attachments)? (is|are|may be) (confidential|intended)",
    r"^The information (contained )?in this (e-?mail|message)",
    r"^If you (are not|have received this).{0,40}(intended recipient|in error)",
    r"^本電郵.{0,20}(機密|保密)",
]


def _cut_at(text: str, patterns: list[str], min_keep: int = 0) -> str:
    """Cut the text at the earliest match (but keep at least min_keep chars)."""
    earliest = len(text)
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.IGNORECASE | re.MULTILINE):
            if m.start() >= min_keep:
                earliest = min(earliest, m.start())
                break
    return text[:earliest]


def strip_quoted(text: str) -> tuple[str, str]:
    """Return (new_message, quoted_thread)."""
    lines = text.splitlines()
    # drop lines quoted with ">" at the end of the message
    body = "\n".join(l for l in lines if not l.lstrip().startswith(">"))
    new = _cut_at(body, _REPLY_MARKERS, min_keep=1)
    quoted = body[len(new):].strip()
    return new, quoted


def clean_email(subject: str, body: str, max_thread_chars: int = 1500) -> dict:
    """
    Returns {"subject", "body", "thread", "language", "text"} where "text" is what
    the AI reads: subject + cleaned body (+ short thread context).
    """
    text = html_to_text(body or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    new, quoted = strip_quoted(text)
    new = _cut_at(new, _DISCLAIMER_MARKERS, min_keep=20)
    new = _cut_at(new, _SIGNATURE_MARKERS, min_keep=20)
    new = re.sub(r"\n{3,}", "\n\n", new).strip()
    quoted = re.sub(r"\n{3,}", "\n\n", quoted).strip()[:max_thread_chars]

    subject = re.sub(r"^\s*((re|fw|fwd|回覆|答复|轉寄|转发)\s*[:：]\s*)+", "", subject or "", flags=re.I).strip()
    language = detect_language(subject + " " + new)
    parts = [f"Subject: {subject}", "", new]
    if quoted:
        parts += ["", "[Earlier messages in the thread]", quoted]
    return {"subject": subject, "body": new, "thread": quoted, "language": language,
            "text": "\n".join(parts).strip()}


def detect_language(text: str) -> str:
    cjk = len(re.findall(r"[一-鿿]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if cjk == 0:
        return "en"
    if latin == 0 or cjk / max(1, cjk + latin / 4) > 0.5:
        return "zh"
    return "mixed"
