"""2단계 요약 스트립과 4단계 내보내기 문서의 숫자가 같은지 확인한다.

2026-12-06 시연 중 "질문 3개를 적었는데 2단계 요약은 답변 반영 40%·질문 2/16,
같은 상태로 내보낸 문서는 46%·답변 3개"로 숫자가 어긋나 보인 적이 있다.
원인은 계산식이 아니라 '어느 시점의 답변으로 계산했는가'였다.

- 답변 저장은 0.7초 디바운스 뒤에 /api/analyze 를 다시 부르므로, 입력 직후 화면에는
  아직 앞 답변까지의 숫자가 남는다. 그 상태로 4단계에서 문서를 만들면 문서는 그 뒤에
  반영된 답변까지 세어 두 숫자가 갈라진다. → 화면은 단계 이동·내보내기 직전에 대기 중인
  답변을 먼저 저장하고(flush) 점검값을 다시 계산한다.
- 문서의 % 는 `int(ratio * 100)` 로 잘라 내 0.29 를 28% 로, 화면(Math.round)은 29% 로
  보여 주는 1%p 차이가 따로 있었다. → 같은 반올림 규칙(_pct)을 쓴다.

여기서는 서버 쪽 계산(내보내기 문서의 숫자 = 그 analysis 의 요약 숫자 = 화면이 쓰는 반올림)
이 어긋나지 않는지 고정한다. 화면 쪽 flush 는 selftest.html 과 브라우저 확인으로 본다.
"""

from __future__ import annotations

import re

from app import export, gap
from app.content import SAMPLE_DRAFT
from app.server import create_app

#: 시연에서 실제로 문제가 된 세 질문 — 2개만 답하면 40%(2/16), 세 번째까지 답하면 46%(3/16).
FILMED_ANSWERS = ["exception::case", "exception::criteria", "rules::base"]


def _answers(ids):
    return {qid: {"text": f"{qid} 에 대한 구체적인 답변입니다. 조건과 담당자를 함께 적었습니다.", "skipped": False}
            for qid in ids}


def _doc_numbers(markdown: str) -> dict:
    """문서 '문서 완성도 요약' 표에서 화면과 비교할 숫자만 뽑는다."""
    draft = re.search(r"\| 초안 기준 커버리지 \| \*\*(\d+)%\*\* \|", markdown)
    effective = re.search(r"\| 답변 반영 커버리지 \| \*\*(\d+)%\*\* \|", markdown)
    progress = re.search(r"\| 질문 진행 \| (\d+)개 중 답변 (\d+)개 · 건너뜀 (\d+)개 · 미답변 (\d+)개 \|", markdown)
    assert draft and effective and progress, "문서 완성도 요약 표를 찾지 못했습니다"
    return {
        "draft": int(draft.group(1)),
        "effective": int(effective.group(1)),
        "total": int(progress.group(1)),
        "answered": int(progress.group(2)),
        "skipped": int(progress.group(3)),
        "unanswered": int(progress.group(4)),
    }


def _screen_numbers(analysis: dict) -> dict:
    """2단계 요약 스트립(app.js renderSummary)이 보여 주는 값."""
    summary = analysis["summary"]
    stats = analysis["stats"]
    return {
        "draft": round(summary["draft_score"] * 100),
        "effective": round(summary["effective_score"] * 100),
        "total": stats["total"],
        "answered": stats["answered"],
        "skipped": stats["skipped"],
        "unanswered": stats["unanswered"],
    }


def test_document_numbers_match_summary_strip():
    for count in (2, 3):
        analysis = gap.assess(SAMPLE_DRAFT, _answers(FILMED_ANSWERS[:count]))
        markdown, _plain = export.build({}, SAMPLE_DRAFT, analysis)
        assert _doc_numbers(markdown) == _screen_numbers(analysis)


def test_filmed_case_two_and_three_answers_do_not_drift():
    """시연에서 보인 그 조합(답변 2개·3개)이 문서에서도 같은 값으로 나온다.

    2026-12-07 시연 당시에는 40%(2/16) → 46%(3/16)이었다. 2026-12-09에 '10 보고·승인 라인'에
    **사전 협의·보고 타이밍(prebrief) 신호를 더해** 그 항목의 분모가 3에서 4로 커지면서
    같은 조합이 39%(2/16) → 44%(3/16)로 바뀌었다. 숫자는 그대로 고정하되, 화면과 문서가
    같은 값을 쓰는지(이 테스트의 본래 목적)는 두 답변 조합 모두에서 계속 확인한다.
    """
    two = gap.assess(SAMPLE_DRAFT, _answers(FILMED_ANSWERS[:2]))
    three = gap.assess(SAMPLE_DRAFT, _answers(FILMED_ANSWERS))

    two_doc = _doc_numbers(export.build({}, SAMPLE_DRAFT, two)[0])
    three_doc = _doc_numbers(export.build({}, SAMPLE_DRAFT, three)[0])

    assert (two_doc["effective"], two_doc["answered"]) == (39, 2)
    assert (three_doc["effective"], three_doc["answered"]) == (44, 3)


def test_percent_rounding_matches_screen_round():
    """int() 절삭이 만들던 1%p 차이(0.29 → 문서 28% / 화면 29%)를 고정한다."""
    cases = {0.29: 29, 0.07: 7, 0.57: 57, 0.455: 46, 0.005: 1, 0.0: 0, 1.0: 100}
    for ratio, expected in cases.items():
        assert export._pct(ratio) == expected

    analysis = {"summary": {"draft_score": 0.29, "effective_score": 0.455,
                            "covered": 0, "partial": 0, "missing": 0, "dimensions": 12},
                "stats": {"total": 16, "answered": 0, "skipped": 0, "unanswered": 16},
                "questions": []}
    numbers = _doc_numbers(export.build({}, SAMPLE_DRAFT, analysis)[0])
    assert (numbers["draft"], numbers["effective"]) == (29, 46)


def test_api_export_uses_the_analysis_it_was_given():
    """/api/analyze 가 준 숫자와 /api/export 문서의 숫자가 같은지(서버 왕복) 확인한다."""
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as client:
        answers = _answers(FILMED_ANSWERS)
        analysis = client.post("/api/analyze", json={"text": SAMPLE_DRAFT, "answers": answers}).get_json()
        document = client.post("/api/export", json={"text": SAMPLE_DRAFT, "answers": answers,
                                                    "analysis": analysis, "meta": {}}).get_json()
    assert _doc_numbers(document["markdown"]) == _screen_numbers(analysis)
    assert _doc_numbers(document["markdown"])["answered"] == 3
