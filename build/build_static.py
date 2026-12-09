"""main 브랜치의 Flask 화면을 GitHub Pages 용 정적 사이트로 빌드한다.

하는 일
1. Flask 테스트 클라이언트로 `/` 를 렌더링해 index.html 을 만든다(템플릿·가이드 12항목 포함).
2. 화면이 서버에 묻던 `/api/...` 응답을 브라우저에서 계산할 수 있도록 필요한 데이터를
   data/*.json 으로 내보낸다(체크리스트 신호·샘플 초안·약관 조문 단위·IDF·용어 가중치).
3. 정적 사이트에서 그대로 쓰는 파일(app.css, app.js, 폰트, 샘플)을 복사한다.
4. 같은 로직을 JS 로 옮긴 demo-core.js 의 결과를 Python 결과와 대조할 수 있도록
   data/expected.json(골든 값)을 만든다.

사용법
    python3 build/build_static.py --repo ../inganingong --site .

`--site` 폴더에 사이트 파일을 쓴다(기존 파일 중 우리가 만드는 것만 덮어쓴다).
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import sys
from pathlib import Path

FIXED_NOW = "2026-11-28 14:00"          # 골든 값 비교용 고정 시각
# 정적 자산 캐시 무효화용 버전. 화면·스크립트를 바꾸고 다시 배포할 때 날짜를 올린다.
# (브라우저가 예전 demo-core.js·app.js 를 그대로 쓰면 고친 화면이 안 보일 수 있다)
ASSET_VERSION = "20261209g"
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#1d5b86"/>'
    '<text x="32" y="45" font-family="Pretendard,Apple SD Gothic Neo,Malgun Gothic,sans-serif"'
    ' font-size="38" font-weight="700" fill="#fff" text-anchor="middle">\uc778</text>'
    '</svg>\n'
)
DEMO_NOTE = (
    "GitHub Pages 정적 시연 버전 · <code>main</code> 브랜치 기준 — "
    "서버·외부 AI 없이 브라우저에서 4단계가 모두 동작합니다"
)


def load_app_modules(repo: Path):
    sys.path.insert(0, str(repo))
    from app import ai_modes, export, gap, internal_terms, masking, terms  # noqa: F401
    from app.checklist import DIMENSIONS, VAGUE_DIMENSIONS, VAGUE_GUARDS, VAGUE_PATTERNS
    from app.content import SAMPLE_DRAFT, SAMPLE_NOTICE, TEMPLATE_TEXT
    from app.parsers import ParsedDocument, parse_bytes
    from app.server import create_app

    return {
        "ai_modes": ai_modes,
        "export": export,
        "gap": gap,
        "internal_terms": internal_terms,
        "masking": masking,
        "terms": terms,
        "DIMENSIONS": DIMENSIONS,
        "VAGUE_PATTERNS": VAGUE_PATTERNS,
        "VAGUE_GUARDS": VAGUE_GUARDS,
        "VAGUE_DIMENSIONS": VAGUE_DIMENSIONS,
        "SAMPLE_DRAFT": SAMPLE_DRAFT,
        "SAMPLE_NOTICE": SAMPLE_NOTICE,
        "TEMPLATE_TEXT": TEMPLATE_TEXT,
        "parse_bytes": parse_bytes,
        "ParsedDocument": ParsedDocument,
        "create_app": create_app,
    }


# ---------------------------------------------------------------------------
# index.html
# ---------------------------------------------------------------------------

def render_index(mods: dict, repo: Path) -> str:
    app = mods["create_app"]()
    client = app.test_client()
    response = client.get("/")
    if response.status_code != 200:
        raise SystemExit(f"index 렌더링 실패: HTTP {response.status_code}")
    html = response.get_data(as_text=True)

    # 정적 경로 (템플릿은 /static/... 으로 렌더링된다 → 같은 폴더 기준 상대 경로로)
    # ?v= 는 캐시 무효화용. 브라우저가 예전 app.js·demo-core.js 를 들고 있으면 고친 화면이 안 보인다.
    ver = ASSET_VERSION
    html = html.replace("/static/app.css", "app.css?v=" + ver)
    html = html.replace(
        '<script src="/static/app.js"></script>',
        f'<script src="demo-core.js?v={ver}"></script>\n'
        f'<script src="demo-api.js?v={ver}"></script>\n'
        f'<script src="app.js?v={ver}"></script>',
    )
    html = html.replace('src="/static/app.js"', 'src="app.js?v=' + ver + '"')
    html = html.replace(
        f'<link rel="stylesheet" href="app.css?v={ver}" />',
        f'<link rel="stylesheet" href="app.css?v={ver}" />\n'
        f'<link rel="stylesheet" href="demo.css?v={ver}" />',
    )
    html = html.replace(
        '<meta name="viewport" content="width=device-width, initial-scale=1" />',
        '<meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        '<link rel="icon" href="favicon.svg" type="image/svg+xml" />',
    )

    # 샘플 파일 링크: 서버 API 대신 저장소에 함께 올린 샘플 파일을 가리킨다.
    html = html.replace('href="/api/samples/handover/md"', 'href="samples/handover_sample.md" download')
    html = html.replace('href="/api/samples/handover/docx"', 'href="samples/handover_sample.docx" download')
    html = html.replace('href="/api/samples/handover/hwpx"', 'href="samples/handover_sample.hwpx" download')
    html = re.sub(r"\s*<a href=\"/api/samples/handover/pdf\">\.pdf</a>", "", html)

    # 정적 시연 안내 한 줄 (상단 바 아래)
    bar = (
        '\n<div class="demo-bar" role="note">\n'
        '  <div class="demo-bar-inner">\n'
        '    <span class="demo-bar-tag">정적 시연</span>\n'
        f'    <span class="demo-bar-text">{DEMO_NOTE}</span>\n'
        '  </div>\n'
        '</div>\n'
    )
    html = html.replace("</header>", "</header>" + bar, 1)

    # 1단계 파일 안내 문구: 정적 버전에서 실제로 읽는 형식만 남긴다.
    html = html.replace(
        ".hwp · .hwpx · .docx · .pdf · .txt · .md (최대 25MB)",
        ".docx · .hwpx · .md · .txt (브라우저에서 바로 읽음)",
    )

    # 3단계 규정 업로드: 브라우저는 PDF 글자를 읽지 못하므로 입력 형식과 안내를 맞춘다.
    html = html.replace(
        'accept=".pdf,.docx,.hwpx,.md,.txt"',
        'accept=".docx,.hwpx,.md,.txt"',
    )
    html = html.replace(
        "내장 샘플은 공개 약관(법제처 게시본)입니다. 사내 규정은 .docx · .hwpx · .md · .txt 파일로 올리면 됩니다.",
        "내장 샘플은 공개 약관(법제처 게시본)입니다. 사내 규정은 .docx · .hwpx · .md · .txt 파일로 올리면 바로 조문을 찾습니다.",
    )
    return html


# ---------------------------------------------------------------------------
# data/*.json
# ---------------------------------------------------------------------------

def checklist_data(mods: dict) -> dict:
    dims = []
    for d in mods["DIMENSIONS"]:
        dims.append({
            "key": d.key,
            "label": d.label,
            "summary": d.summary,
            "guide": d.guide,
            "misses": list(d.misses),
            "example": d.example,
            "signals": [
                {"key": s.key, "label": s.label,
                 "patterns": list(s.patterns), "weight": s.weight}
                for s in d.signals
            ],
            "base_question": d.base_question,
            "signal_questions": dict(d.signal_questions),
            "why": d.why,
        })
    return {
        "dimensions": dims,
        "vague_patterns": [[pattern, reason] for pattern, reason in mods["VAGUE_PATTERNS"]],
        # 모호 표현이라도 이미 기준·양식·명단이 적혀 있으면 묻지 않게 하는 규칙(app/checklist.py).
        "vague_guards": {
            pattern: {rule: list(values) for rule, values in guard.items()}
            for pattern, guard in mods["VAGUE_GUARDS"].items()
        },
        # 모호 표현이 붙을 항목(문장만 보고 추정하면 '팀장'·'공유' 같은 말에 끌린다).
        "vague_dimensions": dict(mods["VAGUE_DIMENSIONS"]),
    }


def samples_data(mods: dict) -> dict:
    return {
        "sample_text": mods["SAMPLE_DRAFT"],
        "sample_notice": mods["SAMPLE_NOTICE"],
        "template_text": mods["TEMPLATE_TEXT"],
    }


def build_regulation(repo: Path, mods: dict):
    """내장 샘플 약관을 조문 단위로 파싱한다(화면 데이터·골든 값이 같은 객체를 쓴다)."""
    terms = mods["terms"]
    pdf = repo / "app" / "samples" / "regulation" / "kepco_basic_supply_terms.pdf"
    parsed = mods["parse_bytes"](pdf.name, pdf.read_bytes())
    return terms.parse_regulation(
        parsed, reg_id="kepco", name="한국전력공사 기본공급약관",
        source_url="https://www.easylaw.go.kr/CSP/FlDownload.laf?flSeq=1776753697728",
        note="전기사업법 제16조에 따라 한전이 공급조건을 정한 공개 약관. 조항 번호와 쪽수는 PDF 원문 기준.",
        version_label=parsed.meta.get("version_label", ""),
    )


def regulation_data(repo: Path, mods: dict) -> dict:
    terms = mods["terms"]
    reg = build_regulation(repo, mods)
    summary = reg.summary()
    summary["warnings"] = []          # 규정 파일 자체의 그림 안내는 화면에 쓰지 않는다
    units = []
    for u in reg.units:
        units.append({
            "article_no": u.article_no,
            "title": u.article_title,
            "chapter": u.chapter,
            "paragraph": u.paragraph,
            "printed_page": u.printed_page,
            "pdf_page": u.pdf_page,
            "kind": u.kind,
            "location": u.location,
            "text": u.text,
            "tokens": terms._tokens(u.text) + terms._tokens(u.article_title),
        })
    return {
        "summary": summary,
        "units": units,
        "idf": reg.idf,
        "terms": reg.matching_terms(),
        "particles": list(terms.PARTICLES),
        "stopwords": sorted(terms.STOPWORDS),
        "aliases": {key: list(value) for key, value in terms.TERM_ALIASES.items()},
        "disclaimer": terms.DISCLAIMER,
    }


# ---------------------------------------------------------------------------
# 골든 값 (demo-core.js 자체 점검용)
# ---------------------------------------------------------------------------

ANSWER_SAMPLE = {
    "exception::case": {"text": "명의변경 서류가 부족해 반려되는 건이 달에 3~4건 있습니다. 대리인이 오면 위임장 원본을 확인합니다.", "skipped": False},
    "exception::escalation": {"text": "이용 정지 처리는 금액과 관계없이 팀장 승인 후 진행합니다.", "skipped": False},
    "pending::items": {"text": "", "skipped": True},
    "documents::path": {"text": "계약 서식 원본은 공유드라이브 고객지원/계약/_양식 폴더에 있습니다.", "skipped": False},
}

#: .docx 표를 파서가 편 그대로의 초안(가상 데이터) — 표 중심 내보내기·서식 행 제외를
#: 서버와 똑같이 하는지 대조하는 데 쓴다(tests/test_export_tables.py 와 같은 자료).
RAIL_DRAFT = """\
| 전동차 검수 근무 인수인계서(2026년 11월 30일 월요일) | 결재 | 인계자 | 인수자 | 팀 장 |
|  |  | 홍길동 (인) | 김철수 (인) |  |
| 소 속 | OO차량사업소 검수팀 | 근무 교대 | 주간조 → 야간조 |
| 작성 일시 | 2026. 11. 30.(월) 17:30 | 인계 / 인수자 | 대리 홍길동 / 주임 김철수 |
1. 금일 편성별 작업 및 입·출고 현황
| 편성번호 | 검수종류 | 작업위치 | 진행상태 | 비고 (특이사항) |
| 312편성 | 일상검수 | 검수고 2번선 | 완료 | 18:10 출고 대기 (출고 전 팬터그래프 압상력 재확인 요망) |
| 341편성 | 임시검수 | 유치선 7번선 | 완료 | 운행 중 승객실 출입문 이음 발생 건 → 도어 행거 롤러 조정 완료 |
| 308편성 | 중정비입고 | 중수선 1번선 | 대기 | 명일 09:00 작업 개시 예정 (전원 차단 및 접지 상태 유지) |
2. 주요 고장 조치 및 중점 확인 사항
| 구 분 | 인계 및 중점 점검 세부 내용 |
| 325편성(월상검수 잔여) | • 보조전원장치(SIV) 냉각팬 소음 간헐적 발생 확인 |
3. 자재 불출 및 공기구·계측기 인계 현황
| 주요 소모품불출 내역 | • 판토그래프 습판 2조(312편성 교체), 제동제륜자 4개(325편성 교체) |
| 공기구 및계측기 현황 | • 디지털 절연저항계 2대, 토크렌치 3개 반납 완료 |
4. 안전 및 기타 전달 사항
| • [작업장 안전] 검수고 4번선 피트(Pit) 내 오일 누유 닦아낸 상태이나 바닥면 미끄럼 주의• [전차선 단전] 명일 새벽 01:00 ~ 04:00 검수고 1~3번선 전차선 단전 작업 예정이므로 접지봉 체결 확인 |
"""

#: 같은 답이 달린 질문 두 개 · 줄바꿈 답변 · 파이프가 든 답변 · 미답변 하나 —
#: 답변 묶기와 표 칸 다듬기를 한 번에 대조한다.
EXPORT_QUESTIONS = [
    {"id": "routine::deadline", "dimension": "routine", "dimension_label": "일상·정기 업무",
     "question": "정기 업무의 정확한 마감일을 적어 주세요.", "answer": "매월 3영업일까지 팀장에게 보고합니다.",
     "status": "answered", "why": "", "priority": "high"},
    {"id": "routine::channel", "dimension": "routine", "dimension_label": "일상·정기 업무",
     "question": "결과물을 어느 시스템에 올리는지 적어 주세요.", "answer": "매월 3영업일까지 팀장에게 보고합니다.",
     "status": "answered", "why": "", "priority": "high"},
    {"id": "exception::criteria", "dimension": "exception", "dimension_label": "예외·돌발 상황 대응",
     "question": "판단 기준은?",
     "answer": "금액이 50만원을 넘으면 팀장 승인.\n기간이 3일을 넘으면 본부장 보고.",
     "status": "answered", "why": "", "priority": "high"},
    {"id": "contacts::channel", "dimension": "contacts", "dimension_label": "연락처·협력 체계",
     "question": "연락처를 적어 주세요", "answer": "A업체 가나다 과장 010-1234-5678 | 문자 우선",
     "status": "answered", "why": "담당자 부재 시 업무가 멈춥니다", "priority": "high"},
    {"id": "verify::how", "dimension": "verify", "dimension_label": "검증·확인 방법",
     "question": "무엇과 대조하나요?", "answer": "", "status": "unanswered",
     "why": "틀렸을 때 정정 절차가 없습니다", "priority": "high"},
]

#: 3단계 '규정 파일 업로드' 자체 점검용 가상 규정 — 회사·사람·기관은 모두 지어낸 값이다.
#: selftest.html 이 이 글을 그대로 브라우저에서 해석해 아래 기대값과 대조한다.
UPLOAD_REGULATION_TEXT = """가온서비스 사내 운영 규정

제1장 총칙

제1조 (목적) 이 규정은 가온서비스의 사내 운영과 업무 처리에 관한 기본 사항을 정하는 것을 목적으로 한다.

제2조 (적용범위) ① 이 규정은 전 직원에게 적용한다. ② 별도로 정한 규정이 있으면 그 규정을 먼저 적용한다.

제2장 계정 및 보안

제3조 (계정의 발급과 회수) ① 신규 입사자의 계정은 입사일 다음 영업일까지 발급한다. ② 퇴사자의 계정은 퇴사일까지 회수하고 접근 기록을 보관한다. ③ 전보자의 권한은 인사발령일부터 3일 이내에 조정한다.

제4조 (비밀번호 관리) ① 비밀번호는 90일마다 변경한다. ② 2단계 인증을 사용한다.

제3장 비용 처리

제5조 (법인카드의 정산) ① 법인카드 사용내역은 매월 5영업일 이내에 정산한다. ② 증빙이 없는 사용내역은 다음 달로 넘기지 아니한다. ③ 정산이 두 달 이상 밀리면 카드 사용을 중지한다.

제6조 (구독 결제) ① SaaS 구독은 팀장 승인을 받아 결제한다. ② 사용하지 않는 구독은 분기마다 해지한다.

별표 1. 정산 제출 서류
"""

#: 위 규정과 짝을 이루는 가상 인수인계 초안(3단계 매칭 대조용).
UPLOAD_HANDOVER_TEXT = """# 인수인계서 — 운영 지원

## 시스템·계정
- 신규 입사자 계정은 입사일 다음 영업일까지 발급하고, 퇴사자 계정은 퇴사일까지 회수합니다.
- 비밀번호는 90일마다 변경하고 2단계 인증을 사용합니다.

## 비용 처리
- 법인카드 사용내역은 매월 5영업일 이내에 정산하고 증빙을 붙입니다.
- 사용하지 않는 SaaS 구독은 분기마다 해지합니다.
"""

#: 그림 보완 메모(여러 줄) — 표 칸 안 줄나눔(<br>)을 대조한다.
IMAGE_CASE = {"image_note": "3쪽 조직도 — 계약팀 3명 · 요금팀 5명\n4쪽 배치표 — 야간조 2명", "image_count": 2}

EXPORT_META = {
    "author": "김하늘 대리",
    "successor": "이도윤 주임",
    "team": "고객지원팀 계약·요금 업무",
    "period": "2026-12-01 ~ 2026-12-05",
    "base": "가상 샘플 인수인계서",
}


class _FixedNow:
    """골든 값이 매일 달라지지 않도록 문서 생성 시각을 고정한다."""

    @classmethod
    def now(cls, tz=None):
        return datetime.datetime(2026, 11, 28, 14, 0)


def expected_data(repo: Path, mods: dict) -> dict:
    gap = mods["gap"]
    export = mods["export"]
    export.datetime = _FixedNow
    masking = mods["masking"]
    terms = mods["terms"]
    sample = mods["SAMPLE_DRAFT"]

    def slim_analysis(result: dict) -> dict:
        return {
            "coverage": [
                {k: row[k] for k in ("key", "status", "draft_ratio", "effective_ratio")}
                for row in result["coverage"]
            ],
            "questions": [
                {k: q.get(k) for k in ("id", "dimension", "priority", "status", "source", "signal")}
                for q in result["questions"]
            ],
            "stats": result["stats"],
            "summary": result["summary"],
        }

    analyses = {
        "sample": slim_analysis(gap.assess(sample, {})),
        "sample_answered": slim_analysis(gap.assess(sample, ANSWER_SAMPLE)),
        "template": slim_analysis(gap.assess(mods["TEMPLATE_TEXT"], {})),
        "table": slim_analysis(gap.assess(RAIL_DRAFT, {})),
    }

    mask_cases = [
        "연락처 010-1111-2222, 메일 a@b.com, 주민 900101-1234567",
        "계약 상대 ㈜한빛시설관리 김도현 과장 (031-555-0102) / 사업자 123-45-67890",
    ]
    masked = [{"text": case, "masked_count": masking.mask_text(case).total,
               "types": [f.label for f in masking.mask_text(case).findings]} for case in mask_cases]

    pdf = repo / "app" / "samples" / "regulation" / "kepco_basic_supply_terms.pdf"
    parsed = mods["parse_bytes"](pdf.name, pdf.read_bytes())
    reg = build_regulation(repo, mods)
    match = terms.match_units(reg, sample)
    terms_expected = {
        "stats": match["stats"],
        "matches": [
            {
                "sentence": item["sentence"],
                "primary": {k: item["primary"][k] for k in
                            ("article_no", "title", "printed_page", "score", "confidence", "matched_terms", "matched_words", "paragraph", "location")},
                "alternatives": [
                    {k: alt[k] for k in ("article_no", "score", "confidence")}
                    for alt in item["alternatives"]
                ],
                "confidence": item["confidence"],
            }
            for item in match["matches"]
        ],
    }

    analysis = gap.assess(sample, ANSWER_SAMPLE)
    markdown, plain = export.build(EXPORT_META, sample, analysis, match)
    image_markdown, image_plain = export.build(
        EXPORT_META, sample, analysis, None,
        image_note=IMAGE_CASE["image_note"], image_count=IMAGE_CASE["image_count"])
    table_analysis = {"questions": EXPORT_QUESTIONS, "summary": {}, "stats": {}}
    table_markdown, table_plain = export.build({}, RAIL_DRAFT, table_analysis)

    upload_doc = mods["ParsedDocument"](filename="가온서비스_사내운영규정.docx", kind="docx",
                                text=UPLOAD_REGULATION_TEXT, pages=[])
    upload_reg = terms.parse_regulation(
        upload_doc, reg_id="up-test", name="가온서비스 사내 운영 규정",
        note="사용자가 올린 규정 파일", uploaded=True)
    upload_match = terms.match_units(upload_reg, UPLOAD_HANDOVER_TEXT)
    upload_units = [{
        "article_no": u.article_no, "title": u.article_title, "chapter": u.chapter,
        "paragraph": u.paragraph, "printed_page": u.printed_page, "pdf_page": u.pdf_page,
        "kind": u.kind, "location": u.location, "text": u.text,
        "tokens": terms._tokens(u.text) + terms._tokens(u.article_title),
    } for u in upload_reg.units]
    upload_expected = {
        "filename": "가온서비스_사내운영규정.docx",
        "text": UPLOAD_REGULATION_TEXT,
        "handover": UPLOAD_HANDOVER_TEXT,
        "summary": upload_reg.summary(),
        "units": upload_units,
        "idf": {token: round(value, 6) for token, value in upload_reg.idf.items()},
        "terms": upload_reg.matching_terms(),
        "matching": {
            "stats": upload_match["stats"],
            "matches": [
                {
                    "sentence": item["sentence"],
                    "primary": {k: item["primary"][k] for k in
                                ("article_no", "title", "printed_page", "score", "confidence",
                                 "matched_terms", "matched_words", "paragraph", "location")},
                    "alternatives": [
                        {k: alt[k] for k in ("article_no", "score", "confidence")}
                        for alt in item["alternatives"]
                    ],
                    "confidence": item["confidence"],
                }
                for item in upload_match["matches"]
            ],
        },
    }

    return {
        "analyses": analyses,
        "masked": masked,
        "terms": terms_expected,
        "export": {"markdown": markdown, "text": plain,
                   "filename": export.filename(EXPORT_META)},
        "export_image": {"markdown": image_markdown, "text": image_plain,
                         "case": IMAGE_CASE},
        "export_table": {"markdown": table_markdown, "text": table_plain,
                         "questions": EXPORT_QUESTIONS},
        "rail_draft": RAIL_DRAFT,
        "answers": ANSWER_SAMPLE,
        "meta": EXPORT_META,
        "upload_regulation": upload_expected,
    }


# ---------------------------------------------------------------------------
# 파일 복사
# ---------------------------------------------------------------------------

def copy_static(repo: Path, site: Path, assets: Path) -> None:
    """정적 사이트 파일을 복사한다. 직접 쓴 파일(demo-*.js, demo.css, selftest.html)은
    build/ 에 원본을 함께 두어, 이 브랜치만으로도 다시 빌드할 수 있게 한다."""
    handwritten = ("demo-core.js", "demo-api.js", "demo.css", "selftest.html")
    build_dir = site / "build"
    build_dir.mkdir(exist_ok=True)
    if (assets / "build_static.py").resolve() != (build_dir / "build_static.py").resolve():
        shutil.copy2(assets / "build_static.py", build_dir / "build_static.py")
    for name in handwritten:
        source = assets / name
        in_build = build_dir / name
        at_root = site / name
        if source.resolve() != in_build.resolve():
            shutil.copy2(source, in_build)
        if source.resolve() != at_root.resolve():
            shutil.copy2(source, at_root)
    # selftest.html 이 불러오는 demo-core.js 도 배포 버전을 따라가게 한다.
    # (고정해 두면 브라우저가 옛 스크립트를 캐시에서 꺼내 점검이 거짓으로 실패한다)
    for path in (build_dir / "selftest.html", site / "selftest.html"):
        html = path.read_text(encoding="utf-8")
        html = re.sub(r'demo-core\.js\?v=[^"\']+', f"demo-core.js?v={ASSET_VERSION}", html)
        path.write_text(html, encoding="utf-8")
    shutil.copy2(repo / "app" / "static" / "app.js", site / "app.js")
    css = (repo / "app" / "static" / "app.css").read_text(encoding="utf-8")
    css = css.replace('url("/static/fonts/PretendardVariable.woff2")', 'url("fonts/PretendardVariable.woff2")')
    (site / "app.css").write_text(css, encoding="utf-8")
    fonts = site / "fonts"
    fonts.mkdir(exist_ok=True)
    shutil.copy2(repo / "app" / "static" / "fonts" / "PretendardVariable.woff2",
                 fonts / "PretendardVariable.woff2")

    samples = site / "samples"
    (samples / "regulation").mkdir(parents=True, exist_ok=True)
    for name in ("handover_sample.md", "handover_sample.docx", "handover_sample.hwpx"):
        shutil.copy2(repo / "app" / "samples" / name, samples / name)
    shutil.copy2(repo / "app" / "samples" / "regulation" / "kepco_basic_supply_terms.pdf",
                 samples / "regulation" / "kepco_basic_supply_terms.pdf")


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=None, separators=(",", ":")),
                    encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="../inganingong")
    ap.add_argument("--site", default=".")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    site = Path(args.site).resolve()
    site.mkdir(parents=True, exist_ok=True)

    mods = load_app_modules(repo)

    (site / "index.html").write_text(render_index(mods, repo), encoding="utf-8")
    write_json(site / "data" / "checklist.json", checklist_data(mods))
    write_json(site / "data" / "samples.json", samples_data(mods))
    write_json(site / "data" / "regulation.json", regulation_data(repo, mods))
    write_json(site / "data" / "expected.json", expected_data(repo, mods))
    (site / ".nojekyll").write_text("", encoding="utf-8")
    (site / "favicon.svg").write_text(FAVICON_SVG, encoding="utf-8")
    copy_static(repo, site, Path(__file__).resolve().parent)

    sizes = {p.name: p.stat().st_size for p in sorted((site / "data").iterdir())}
    print("index.html", (site / "index.html").stat().st_size, "bytes")
    for name, size in sizes.items():
        print(f"data/{name}", size, "bytes")


if __name__ == "__main__":
    main()
