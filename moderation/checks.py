from debates.api_contract import ContractError

from .models import BannedWord
from .safe_contexts import safe_spans


def _normalize(text):
    return "".join(text.lower().split())


def _index(text):
    """공백을 지운 글자열과, 각 글자가 원문 단어의 첫 글자·끝 글자인지 표시를 만든다."""
    chars, starts, ends = [], [], []
    for token in text.lower().split():
        last = len(token) - 1
        for position, char in enumerate(token):
            chars.append(char)
            starts.append(position == 0)
            ends.append(position == last)
    return "".join(chars), starts, ends


def _contains(indexed, pattern):
    """공백을 무시하고 찾되, 여러 단어에 걸친 일치는 단어 경계에서 시작하고 끝날 때만 인정한다.

    "씨 발", "sec ret wo rd" 같은 띄어 쓰기 우회는 잡고, "김씨 발언"처럼 앞 단어 끝과 뒤 단어 앞이
    우연히 이어져 생기는 일치는 걸리지 않게 한다.
    """
    text, starts, ends = indexed
    # 정상 문맥(예: 시발점, 후보지, 강조하고자) 안에 든 일치는 건너뛴다. safe_contexts.py 참고.
    safe = safe_spans(text, pattern)
    at = text.find(pattern)
    while at != -1:
        last = at + len(pattern) - 1
        crosses_words = any(ends[i] for i in range(at, last))
        inside_safe = any(start <= at and last < end for start, end in safe)
        if (not crosses_words or (starts[at] and ends[last])) and not inside_safe:
            return True
        at = text.find(pattern, at + 1)
    return False


def require_no_banned_words(*texts):
    targets = [_index(text) for text in texts if text]
    if not targets:
        return
    words = BannedWord.objects.filter(level=BannedWord.Level.BLOCK).values_list("word", flat=True)
    # Skip words that are blank after normalizing; an empty pattern would match every text.
    patterns = [word for word in map(_normalize, words) if word]
    if any(_contains(target, pattern) for pattern in patterns for target in targets):
        # Never reveal which word matched.
        raise ContractError(400, "BANNED_WORD", "금지 표현이 포함되어 있어요. 수정해주세요")
