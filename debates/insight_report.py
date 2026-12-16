"""종료된 토론 하나를 판매·제공용 비식별 분석 리포트로 만든다(데이터 수익화 4단계 '상품화').

원칙
- 개인을 식별할 수 있는 값(회원 id, 닉네임, 익명 번호, 참여자 id, 이메일, 전화번호)은 넣지 않는다.
- 참여자가 MIN_TRANSITION_PARTICIPANTS(20)명 미만이면 앱 결과 화면과 같이 입장 이동·변경 인원·
  설득 방향·인구통계를 넣지 않는다. 최종 선택 인원과 AI 정리, 설득 의견 순위는 넣는다.
- 인구통계는 지금 통계 공개에 동의한 회원만 센다(결과 화면과 같은 demographic_distributions).
- 의견 본문은 공개(VISIBLE) 상태이고 탈퇴하지 않은 회원의 글에서만 앞부분을 짧게 인용한다.
- 저장하지 않고 조회만 한다. DB 변경이 없다.
"""
from collections import Counter

from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import User
from discussions.models import AIIssueMap, AISummary, Opinion, Persuasion

from .demographics import demographic_distributions, participants_for_result
from .models import Debate, Stance
from .results import MIN_TRANSITION_PARTICIPANTS, summarize_stances

SCHEMA_VERSION = 1
TOP_OPINIONS = 5
EXCERPT_CHARS = 200
STANCE_ORDER = (Stance.PRO, Stance.CON, Stance.NEUTRAL)
LABEL = {s.value: s.label for s in Stance}


class ReportUnavailable(Exception):
    """리포트를 만들 수 없는 토론(진행 중, 취소, 없음)."""


def _iso(value):
    return timezone.localtime(value).isoformat() if value else None


def _rate(part, total):
    return round(part / total, 4) if total else None


def _excerpt(text, limit=EXCERPT_CHARS):
    from datasales.privacy import mask_personal

    text = mask_personal(" ".join((text or "").split()))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def load_closed_debate(debate_id, *, now=None):
    now = now or timezone.now()
    debate = (
        Debate.objects.with_deadline().select_related("category").filter(pk=debate_id).first()
    )
    if debate is None:
        raise ReportUnavailable(f"토론 {debate_id}이(가) 없어요.")
    if debate.effective_status(now) != Debate.Status.CLOSED:
        raise ReportUnavailable(f"토론 {debate_id}은(는) 종료된 토론이 아니에요({debate.status}).")
    return debate


def _stance_section(debate):
    groups = list(
        participants_for_result(debate)
        .values("initial_stance", "current_stance")
        .annotate(count=Count("id"))
        .order_by("initial_stance", "current_stance")
    )
    summary = summarize_stances(groups)
    total = summary["total_participants"]
    initial = Counter()
    for row in groups:
        initial[row["initial_stance"]] += row["count"]
    final = {
        Stance.PRO.value: summary["final_pro"],
        Stance.CON.value: summary["final_con"],
        Stance.NEUTRAL.value: summary["final_neutral"],
    }
    section = {
        "totalParticipants": total,
        "final": {s.value: {"count": final[s.value], "rate": _rate(final[s.value], total)} for s in STANCE_ORDER},
    }
    detailed = total >= MIN_TRANSITION_PARTICIPANTS
    section["detailed"] = detailed
    if not detailed:
        return section, total
    section["initial"] = {
        s.value: {"count": initial[s.value], "rate": _rate(initial[s.value], total)} for s in STANCE_ORDER
    }
    section["kept"] = summary["stance_kept_count"]
    section["changed"] = summary["stance_changed_count"]
    section["changeRate"] = _rate(summary["stance_changed_count"], total)
    section["transitions"] = [
        {"from": t["from"], "to": t["to"], "count": t["count"]}
        for t in summary["sankey_data"] if t["count"]
    ]
    section["changeRateByInitialStance"] = {
        s.value: _rate(
            sum(t["count"] for t in summary["sankey_data"] if t["from"] == s.value and t["to"] != s.value),
            initial[s.value],
        )
        for s in STANCE_ORDER
    }
    return section, total


def _public_opinions(debate):
    return Opinion.objects.filter(debate=debate, status=Opinion.Status.VISIBLE).exclude(
        participant__user__status=User.Status.DELETED
    )


def _approved_insight(debate):
    from datasales.models import DebateInsight

    return DebateInsight.objects.filter(debate=debate).first()


def _persuasion_section(debate, detailed, flagged=()):
    # 결과 통계와 같은 기준: 마감 전에 탈퇴한 회원의 입장 변경은 세지 않는다.
    cutoff = debate.closed_at or debate.deadline
    withdrawn = Q(persuaded_user__status=User.Status.DELETED) & (
        Q(persuaded_user__deleted_at__isnull=True) | Q(persuaded_user__deleted_at__lte=cutoff)
    )
    persuasions = Persuasion.objects.filter(opinion__debate=debate).exclude(withdrawn)
    total = persuasions.count()
    by_opinion = dict(
        persuasions.values("opinion_id").annotate(n=Count("id")).values_list("opinion_id", "n")
    )
    # AI·관리자가 개인정보 의심으로 표시한 글은 인용하지 않는다.
    candidates = _public_opinions(debate).filter(pk__in=by_opinion.keys()).exclude(pk__in=[int(i) for i in flagged])
    ranked = sorted(
        candidates.values(
            "id", "stance_at_write", "content_plain", "content", "parent_id", "upvote_count", "downvote_count",
            "reply_count",
        ),
        key=lambda o: (-by_opinion[o["id"]], -o["upvote_count"], o["id"]),
    )[:TOP_OPINIONS]
    section = {
        "total": total,
        "topOpinions": [
            {
                "rank": rank,
                "kind": "REBUTTAL" if o["parent_id"] else "OPINION",
                "stanceAtWrite": o["stance_at_write"],
                "persuadedCount": by_opinion[o["id"]],
                "upvotes": o["upvote_count"],
                "downvotes": o["downvote_count"],
                "replies": o["reply_count"],
                "excerpt": _excerpt(o["content_plain"] or o["content"]),
            }
            for rank, o in enumerate(ranked, start=1)
        ],
    }
    if detailed:
        section["byDirection"] = [
            {"from": row["from_stance"], "to": row["to_stance"], "count": row["n"]}
            for row in persuasions.values("from_stance", "to_stance").annotate(n=Count("id"))
            .order_by("-n", "from_stance", "to_stance")
        ]
    return section


def _content_section(debate):
    posts = _public_opinions(debate)
    counts = posts.aggregate(
        opinions=Count("id", filter=Q(parent__isnull=True)),
        rebuttals=Count("id", filter=Q(parent__isnull=False)),
    )
    by_stance = dict(
        posts.filter(parent__isnull=True).values("stance_at_write").annotate(n=Count("id"))
        .values_list("stance_at_write", "n")
    )
    counts["opinionsByStance"] = {s.value: by_stance.get(s.value, 0) for s in STANCE_ORDER}
    return counts


def _ai_section(debate):
    summaries = []
    for stance in STANCE_ORDER:
        row = AISummary.objects.filter(debate=debate, stance=stance).order_by("-created_at", "-id").first()
        if row and row.summary_text:
            summaries.append({"stance": stance.value, "text": row.summary_text})
    issue_map = AIIssueMap.objects.filter(debate=debate).order_by("-created_at", "-id").first()
    issues = []
    for issue in (issue_map.issues if issue_map else []) or []:
        if not isinstance(issue, dict):
            continue
        issues.append({
            "title": issue.get("title"),
            "pro": (issue.get("pro") or {}).get("text") if isinstance(issue.get("pro"), dict) else None,
            "con": (issue.get("con") or {}).get("text") if isinstance(issue.get("con"), dict) else None,
        })
    return {"summaries": summaries, "issues": issues}


def build_report(debate_id, *, now=None):
    now = now or timezone.now()
    debate = load_closed_debate(debate_id, now=now)
    stance, total = _stance_section(debate)
    detailed = stance["detailed"]
    insight = _approved_insight(debate)
    report = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _iso(now),
        "debate": {
            "id": debate.pk,
            "title": debate.title,
            "type": debate.type,
            "category": debate.category.name if debate.category_id else None,
            "startedAt": _iso(debate.started_at),
            "closedAt": _iso(debate.closed_at or debate.deadline),
        },
        "content": _content_section(debate),
        "stance": stance,
        "persuasion": _persuasion_section(debate, detailed, insight.flagged_opinion_ids if insight else ()),
        "ai": _ai_section(debate),
        "demographics": None,
        "analysis": None,
        "privacy": {
            "minimumParticipants": MIN_TRANSITION_PARTICIPANTS,
            "detailedStatistics": detailed,
            "personalIdentifiers": "excluded",
            "demographicsBasis": "statistics_consent",
        },
    }
    if insight and insight.analysis_status == "APPROVED":
        # 사람이 승인한 AI 분석만 넣는다. 근거 글 번호는 빼고 문장만 넣는다.
        report["analysis"] = {
            "factors": [{"from": f["from"], "to": f["to"], "text": f["text"]} for f in insight.factors],
            "conditions": [{"stance": c["stance"], "text": c["text"]} for c in insight.conditions],
            "reviewedAt": _iso(insight.reviewed_at),
        }
    if detailed:
        gender, age, region = demographic_distributions(debate, minimum_participants=MIN_TRANSITION_PARTICIPANTS)
        if gender is not None:
            report["demographics"] = {"gender": gender, "age": age, "region": region}
    return report


# ---- Markdown -------------------------------------------------------------

GENDER_LABEL = {g.value: g.label for g in User.Gender}


def _when(value):
    return value[:16].replace("T", " ") if value else "-"


def _pct(rate):
    return "-" if rate is None else f"{rate * 100:.1f}%"


def render_markdown(report):
    d, st, ps, ai, ct = report["debate"], report["stance"], report["persuasion"], report["ai"], report["content"]
    lines = [
        f"# 토론 분석 리포트 — {d['title']}",
        "",
        f"- 토론 번호: {d['id']} / 분야: {d['category'] or '-'} / 방식: {'끝장토론' if d['type'] == 'ENDLESS' else '간단토론'}",
        f"- 진행: {_when(d['startedAt'])} ~ {_when(d['closedAt'])}",
        f"- 작성: {_when(report['generatedAt'])} (리포트 형식 v{report['schemaVersion']})",
        "",
        "## 1. 참여 규모",
        "",
        f"- 참여자 {st['totalParticipants']}명, 의견 {ct['opinions']}개, 반박 {ct['rebuttals']}개",
        "- 입장별 의견 수: " + ", ".join(f"{LABEL[k]} {v}개" for k, v in ct["opinionsByStance"].items()),
        "",
        "## 2. 최종 입장",
        "",
        "| 입장 | 처음 | 최종 |",
        "| --- | --- | --- |",
    ]
    for s in STANCE_ORDER:
        first = st.get("initial", {}).get(s.value)
        first_text = f"{first['count']}명 ({_pct(first['rate'])})" if first else "비공개"
        last = st["final"][s.value]
        lines.append(f"| {s.label} | {first_text} | {last['count']}명 ({_pct(last['rate'])}) |")
    lines.append("")
    if st["detailed"]:
        lines += [
            f"- 입장을 바꾼 사람: {st['changed']}명 ({_pct(st['changeRate'])}), 유지: {st['kept']}명",
            "- 처음 입장별 변경 비율: " + ", ".join(
                f"{LABEL[k]} {_pct(v)}" for k, v in st["changeRateByInitialStance"].items()
            ),
            "",
            "### 입장 이동",
            "",
            "| 처음 → 최종 | 인원 |",
            "| --- | --- |",
        ]
        lines += [f"| {LABEL[t['from']]} → {LABEL[t['to']]} | {t['count']}명 |" for t in st["transitions"]]
        lines.append("")
    else:
        lines += [
            f"- 참여자가 {report['privacy']['minimumParticipants']}명 미만이라 처음 입장, 입장 이동, "
            "설득 방향, 참여자 분포는 넣지 않았습니다.",
            "",
        ]
    lines += ["## 3. 생각을 바꾼 의견(영업)", "", f"- 영업으로 기록된 입장 변경: {ps['total']}건", ""]
    if ps.get("byDirection"):
        lines += ["| 방향 | 건수 |", "| --- | --- |"]
        lines += [f"| {LABEL[r['from']]} → {LABEL[r['to']]} | {r['count']}건 |" for r in ps["byDirection"]]
        lines.append("")
    if ps["topOpinions"]:
        for o in ps["topOpinions"]:
            kind = "반박" if o["kind"] == "REBUTTAL" else "의견"
            lines.append(
                f"{o['rank']}. [{LABEL[o['stanceAtWrite']]} {kind}] {o['persuadedCount']}명 설득 · "
                f"공감 {o['upvotes']} · 비공감 {o['downvotes']} · 답글 {o['replies']}"
            )
            lines.append(f"   > {o['excerpt']}")
        lines.append("")
    else:
        lines += ["- 영업으로 지정된 공개 의견이 없습니다.", ""]
    lines += ["## 4. AI 정리", ""]
    if ai["summaries"]:
        lines += [f"- **{LABEL[s['stance']]}**: {s['text']}" for s in ai["summaries"]]
        lines.append("")
    if ai["issues"]:
        lines += ["### 쟁점", ""]
        for i, issue in enumerate(ai["issues"], start=1):
            lines.append(f"{i}. **{issue['title']}**")
            if issue["pro"]:
                lines.append(f"   - 찬성: {issue['pro']}")
            if issue["con"]:
                lines.append(f"   - 반대: {issue['con']}")
        lines.append("")
    if not ai["summaries"] and not ai["issues"]:
        lines += ["- 저장된 AI 요약·쟁점 정리가 없습니다.", ""]
    an = report.get("analysis")
    if an:
        lines += ["### 생각이 바뀐 이유(AI 분석, 검수 완료)", ""]
        lines += [f"- {LABEL[f['from']]} → {LABEL[f['to']]}: {f['text']}" for f in an["factors"]] or ["- 정리된 요인이 없습니다."]
        lines.append("")
        if an["conditions"]:
            lines += ["### 수용 조건(AI 분석, 검수 완료)", ""]
            lines += [f"- {LABEL[c['stance']]} 측: {c['text']}" for c in an["conditions"]]
            lines.append("")
    lines += ["## 5. 참여자 분포(통계 공개 동의자 기준)", ""]
    demo = report["demographics"]
    if demo:
        for key, title in (("gender", "성별"), ("age", "연령대"), ("region", "지역")):
            lines.append(f"- {title}: " + ", ".join(
                f"{GENDER_LABEL.get(r['label'], r['label'])} {r['count']}명({r['percentage']}%)" for r in demo[key]
            ))
        lines.append("")
    else:
        lines += [f"- 참여자 {report['privacy']['minimumParticipants']}명 미만이라 넣지 않았습니다.", ""]
    lines += [
        "## 6. 개인정보 처리",
        "",
        "- 회원 번호, 닉네임, 익명 번호, 연락처 등 개인을 식별할 수 있는 정보는 넣지 않았습니다.",
        "- 의견 인용은 공개 상태이고 탈퇴하지 않은 회원의 글에서 앞부분만 옮겼습니다.",
        "- 참여자 분포는 통계 공개에 동의한 회원만 셌고, 동의하지 않은 회원은 '미응답'으로 셌습니다.",
        "",
    ]
    return "\n".join(lines)
