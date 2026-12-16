"""판매·공개 전에 인용문에서 개인정보를 가린다.

1차: 정규식으로 전화번호·이메일·주민등록번호·카드번호처럼 형식이 뚜렷한 값을 가린다.
2차: 실명·소속·주소처럼 형식이 없는 정보는 AI 분석 때 Gemini가 의심 글을 표시하고(flagged_opinion_ids),
     그 글은 인용하지 않는다. 관리자가 검수 화면에서 표시를 고칠 수 있다.
"""
import re

PATTERNS = [
    ("[이메일]", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("[주민등록번호]", re.compile(r"\b\d{6}\s*-\s*[1-8]\d{6}\b")),
    ("[카드번호]", re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")),
    ("[전화번호]", re.compile(r"(?<!\d)(?:\+?82[\s-]?)?0?1[016789][\s.-]?\d{3,4}[\s.-]?\d{4}(?!\d)")),
    ("[전화번호]", re.compile(r"(?<!\d)0(?:2|[3-6][1-5])[\s.-]?\d{3,4}[\s.-]?\d{4}(?!\d)")),
    ("[링크]", re.compile(r"https?://\S+|www\.\S+")),
]


def mask_personal(text):
    for label, pattern in PATTERNS:
        text = pattern.sub(label, text)
    return text


def has_personal(text):
    return any(pattern.search(text) for _, pattern in PATTERNS)
