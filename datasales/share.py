"""공유·검색용 '토론 이야기' 페이지(서버가 HTML을 그린다).

웹 앱은 브라우저에서 스크립트로 화면을 그려서 검색 로봇과 카카오톡·SNS 미리보기가 본문을 읽지 못한다.
이 페이지는 본문과 미리보기 정보(Open Graph)를 HTML에 직접 넣는다.
CloudFront에서 yeongup.shop/s/* 요청을 이 서버로 보내 https://yeongup.shop/s/<번호> 주소로 쓴다.

- /s/<debate_id>  : 발행된 이야기 한 편(없으면 404)
- /s/sitemap.xml  : 발행된 이야기 주소 목록(검색 등록용)
- /s/feed.xml     : 최근 이야기 RSS(블로그·구독 연동용)
"""
from email.utils import format_datetime

from django.conf import settings
from django.http import HttpResponse, HttpResponseNotFound
from django.utils.html import escape
from django.views.decorators.http import require_GET

from debates.insight_report import ReportUnavailable

from .stories import published, story_detail

LABEL = {"PRO": "찬성", "CON": "반대", "NEUTRAL": "유보"}
COLOR = {"PRO": "#4A65C0", "CON": "#C95A52", "NEUTRAL": "#7C828C"}
CACHE = "public, max-age=300"
FEED_SIZE = 30


def site():
    return settings.PUBLIC_SITE_URL.rstrip("/")


def share_url(debate_id):
    return f"{site()}/s/{debate_id}"


def app_url(debate_id):
    return f"{site()}/stories/{debate_id}"


def _pct(rate):
    return "-" if rate is None else f"{round(rate * 100)}%"


def _description(story):
    return " ".join(story["body"].split())[:150]


PAGE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} | 영업중</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{url}">
<link rel="alternate" type="application/rss+xml" title="영업중 토론 이야기" href="{site}/s/feed.xml">
<meta property="og:type" content="article">
<meta property="og:site_name" content="영업중">
<meta property="og:locale" content="ko_KR">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{site}/icons/icon-512.png">
<meta property="article:published_time" content="{published}">
<meta property="article:section" content="{category}">
<meta name="twitter:card" content="summary">
<link rel="icon" href="{site}/icons/icon-192.png">
<style>
  body {{ margin: 0; background: #F4F5F7; color: #16181C; font-family: Pretendard, -apple-system, "Apple SD Gothic Neo", "Noto Sans KR", sans-serif; }}
  main {{ max-width: 680px; margin: 0 auto; padding: 24px 20px 48px; background: #fff; min-height: 100vh; box-sizing: border-box; }}
  .brand {{ display: flex; align-items: center; gap: 8px; font-weight: 900; font-size: 18px; color: #16181C; text-decoration: none; }}
  .brand img {{ width: 28px; height: 28px; border-radius: 7px; }}
  .meta {{ color: #6F7682; font-size: 13px; margin: 24px 0 4px; }}
  h1 {{ font-size: 26px; line-height: 1.35; letter-spacing: -0.5px; margin: 0 0 6px; }}
  .topic {{ color: #6F7682; font-size: 14px; margin: 0 0 20px; }}
  .stats {{ display: flex; flex-wrap: wrap; gap: 20px; padding: 16px; border: 1px solid #E6E8EB; border-radius: 18px; margin-bottom: 24px; }}
  .stat span {{ display: block; color: #6F7682; font-size: 13px; }}
  .stat b {{ font-size: 18px; }}
  p {{ font-size: 16px; line-height: 1.75; margin: 0 0 16px; }}
  h2 {{ font-size: 18px; margin: 28px 0 12px; }}
  blockquote {{ margin: 0 0 14px; padding-left: 12px; border-left: 3px solid; }}
  blockquote small {{ display: block; color: #6F7682; margin-bottom: 4px; }}
  .issue {{ padding: 14px 16px; border: 1px solid #E6E8EB; border-radius: 16px; margin-bottom: 10px; }}
  .issue b {{ display: block; margin-bottom: 6px; }}
  .open {{ display: block; margin-top: 32px; text-align: center; padding: 16px; border-radius: 14px; background: #16181C; color: #fff; font-weight: 700; text-decoration: none; }}
</style>
</head>
<body>
<main>
  <a class="brand" href="{site}/"><img src="{site}/icons/icon-192.png" alt="">영업중</a>
  <article>
    <div class="meta">{category} · {published_label}</div>
    <h1>{title}</h1>
    <div class="topic">{debate_title}</div>
    <div class="stats">{stats}</div>
    {body}
    {opinions}
    {issues}
  </article>
  <a class="open" href="{app}">영업중에서 이어 보기</a>
</main>
</body>
</html>
"""


def render_story(story):
    s = story["stats"]
    stats = [f'<div class="stat"><span>참여</span><b>{s["participants"]:,}명</b></div>']
    stats += [f'<div class="stat"><span>{LABEL[k]}</span><b style="color:{COLOR[k]}">{_pct(s["final"].get(k))}</b></div>'
              for k in ("PRO", "CON", "NEUTRAL")]
    if s["changeRate"] is not None:
        stats.append(f'<div class="stat"><span>입장 변경</span><b>{_pct(s["changeRate"])}</b></div>')
    body = "\n".join(f"<p>{escape(p)}</p>" for p in story["body"].splitlines() if p.strip())
    opinions = ""
    if story["persuasiveOpinions"]:
        opinions = "<h2>생각을 바꾼 의견</h2>" + "".join(
            f'<blockquote style="border-color:{COLOR[o["stanceAtWrite"]]}"><small>{LABEL[o["stanceAtWrite"]]} · '
            f'{o["persuadedCount"]}명이 이 의견에 입장을 바꿨어요</small>{escape(o["excerpt"])}</blockquote>'
            for o in story["persuasiveOpinions"])
    issues = ""
    if story["issues"]:
        rows = []
        for issue in story["issues"]:
            sides = "".join(f'<div><span style="color:{COLOR[k]}">{LABEL[k]}</span> {escape(issue[k.lower()])}</div>'
                            for k in ("PRO", "CON") if issue.get(k.lower()))
            rows.append(f'<div class="issue"><b>{escape(issue["title"] or "")}</b>{sides}</div>')
        issues = "<h2>쟁점</h2>" + "".join(rows)
    published = story["publishedAt"] or ""
    return PAGE.format(
        title=escape(story["title"]), description=escape(_description(story)), url=share_url(story["debateId"]),
        site=site(), app=app_url(story["debateId"]), published=published, published_label=published[:10].replace("-", "."),
        category=escape(story["category"]), debate_title=escape(story["debateTitle"]), stats="".join(stats),
        body=body, opinions=opinions, issues=issues,
    )


NOT_FOUND = """<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>영업중</title></head>
<body style="font-family:sans-serif;padding:40px;text-align:center">
<p>찾는 토론 이야기가 없어요.</p><p><a href="{site}/stories">토론 이야기 목록</a></p></body></html>"""


@require_GET
def story_page(request, debate_id):
    insight = published().filter(debate_id=debate_id).first()
    if insight is None:
        return HttpResponseNotFound(NOT_FOUND.format(site=site()))
    try:
        html = render_story(story_detail(insight))
    except ReportUnavailable:
        return HttpResponseNotFound(NOT_FOUND.format(site=site()))
    response = HttpResponse(html, content_type="text/html; charset=utf-8")
    response["Cache-Control"] = CACHE
    return response


@require_GET
def sitemap(request):
    urls = "".join(
        f"<url><loc>{share_url(i.debate_id)}</loc><lastmod>{i.published_at.date().isoformat()}</lastmod></url>"
        for i in published() if i.published_at)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    response = HttpResponse(xml, content_type="application/xml; charset=utf-8")
    response["Cache-Control"] = CACHE
    return response


@require_GET
def feed(request):
    items = []
    for i in published()[:FEED_SIZE]:
        description = escape(" ".join(i.story_body.split())[:300])
        items.append(
            f"<item><title>{escape(i.story_title)}</title><link>{share_url(i.debate_id)}</link>"
            f"<guid isPermaLink=\"true\">{share_url(i.debate_id)}</guid><category>{escape(i.debate.category.name)}</category>"
            f"<pubDate>{format_datetime(i.published_at) if i.published_at else ''}</pubDate>"
            f"<description>{description}</description></item>")
    xml = ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>영업중 토론 이야기</title>'
           f"<link>{site()}/stories</link><description>끝난 토론에서 무엇이 생각을 바꿨는지</description>"
           f"<language>ko</language>{''.join(items)}</channel></rss>")
    response = HttpResponse(xml, content_type="application/rss+xml; charset=utf-8")
    response["Cache-Control"] = CACHE
    return response
