"""
Email text processing (standard library only).

clean_email()      HTML to text; removes quoted replies, signatures and
                   disclaimers; detects English / Chinese. Its "text" is what
                   the AI reads.
tokenize()         English words + Chinese character pairs, for similarity scores.
text_similarity()  how many words two texts share (0 to 1).
keyword_hits()     which category keywords appear in an email. A hint for the
                   AI and Baseline A of the evaluation, never the decision.
"""

from __future__ import annotations

import html
import math
import re
from collections import Counter
from html.parser import HTMLParser

CJK = r"[一-鿿]"    # one Chinese character

# A line that starts the quoted earlier message in a reply or forward
REPLY_MARKERS = [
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
SIGNATURE_MARKERS = [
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
DISCLAIMER_MARKERS = [
    r"^(CONFIDENTIALITY|DISCLAIMER|IMPORTANT)[:\s]",
    r"^This (e-?mail|message)( and any attachments)? (is|are|may be) (confidential|intended)",
    r"^The information (contained )?in this (e-?mail|message)",
    r"^If you (are not|have received this).{0,40}(intended recipient|in error)",
    r"^本電郵.{0,20}(機密|保密)",
]

STOPWORDS = set("""
a an the and or but if then else of to in on at by for with from as is are was were be been being
i me my we our you your he she it they them their this that these those there here have has had do
does did can could will would shall should may might must not no yes please thanks thank hi hello dear
regards best kind so also just very about into after before up down out over again any all some
""".split())


class _HtmlToText(HTMLParser):
    BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}
    HIDDEN_TAGS = ("style", "script", "head")

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN_TAGS:
            self.hidden += 1
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN_TAGS and self.hidden:
            self.hidden -= 1
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _cut_at_first(text: str, patterns: list[str], min_keep: int = 0) -> str:
    """Cut the text where the earliest pattern matches, keeping at least min_keep characters."""
    earliest = len(text)
    for pattern in patterns:
        for m in re.finditer(pattern, text, flags=re.IGNORECASE | re.MULTILINE):
            if m.start() >= min_keep:
                earliest = min(earliest, m.start())
                break
    return text[:earliest]


def clean_email(subject: str, body: str, max_thread_chars: int = 1500) -> dict:
    """
    Returns {"subject", "body", "thread", "language", "text"}.
    "text" is what the AI reads: subject + cleaned body (+ a short part of the thread).
    """
    text = body or ""
    if re.search(r"<[a-zA-Z/!][^>]*>", text):              # HTML mail
        parser = _HtmlToText()
        parser.feed(text)
        text = html.unescape("".join(parser.parts))
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)

    # Split the new message from the quoted thread, then drop disclaimer and signature
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))
    new = _cut_at_first(text, REPLY_MARKERS, min_keep=1)
    thread = text[len(new):].strip()
    new = _cut_at_first(new, DISCLAIMER_MARKERS, min_keep=20)
    new = _cut_at_first(new, SIGNATURE_MARKERS, min_keep=20)
    new = re.sub(r"\n{3,}", "\n\n", new).strip()
    thread = re.sub(r"\n{3,}", "\n\n", thread).strip()[:max_thread_chars]

    subject = re.sub(r"^\s*((re|fw|fwd|回覆|答复|轉寄|转发)\s*[:：]\s*)+", "", subject or "", flags=re.I).strip()

    # Language: count Chinese characters against Latin letters (4 letters ~ 1 word)
    sample = subject + " " + new
    cjk, latin = len(re.findall(CJK, sample)), len(re.findall(r"[A-Za-z]", sample))
    if cjk == 0:
        language = "en"
    elif latin == 0 or cjk / max(1, cjk + latin / 4) > 0.5:
        language = "zh"
    else:
        language = "mixed"

    parts = [f"Subject: {subject}", "", new]
    if thread:
        parts += ["", "[Earlier messages in the thread]", thread]
    return {"subject": subject, "body": new, "thread": thread, "language": language,
            "text": "\n".join(parts).strip()}


def tokenize(text: str) -> list[str]:
    """English words (lower case, no stopwords) + pairs of Chinese characters."""
    text = (text or "").lower()
    tokens = [w for w in re.findall(r"[a-z][a-z0-9\-]+|\d+", text) if w not in STOPWORDS]
    for run in re.findall(CJK + "+", text):
        if len(run) == 1:
            tokens.append(run)
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    """Cosine similarity of two sparse vectors {term: weight}."""
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0


def text_similarity(a: str, b: str) -> float:
    """0 = no words in common, 1 = the same words."""
    return cosine(Counter(tokenize(a)), Counter(tokenize(b)))


def keyword_hits(subject: str, body: str, categories: list[dict]) -> list[dict]:
    """
    Categories whose keywords appear in the email, best first:
    [{"category_id", "category", "score", "subject_hits", "content_hits"}]
    A subject keyword in the subject scores 2; a content keyword anywhere scores 1.
    """
    subject, body = (subject or "").lower(), (body or "").lower()

    def found(keyword: str, text: str) -> bool:
        kw = keyword.strip().lower()
        if not kw:
            return False
        if re.search(CJK, kw):                     # Chinese has no spaces: plain substring
            return kw in text
        return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text) is not None

    hits = []
    for c in categories:
        in_subject = [k for k in c.get("subject_keywords", []) if found(k, subject)]
        in_content = [k for k in c.get("content_keywords", []) if found(k, body) or found(k, subject)]
        score = 2.0 * len(in_subject) + 1.0 * len(in_content)
        if score > 0:
            hits.append({"category_id": c["id"], "category": c["name"], "score": score,
                         "subject_hits": in_subject, "content_hits": in_content})
    hits.sort(key=lambda h: -h["score"])
    return hits
