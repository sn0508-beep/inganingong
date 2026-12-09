"""2단계 질문 은행(12항목)·모호 표현·원클릭 답변 칩의 회귀 검사.

2026-12-09 '꼬리질문 실무 디테일' 작업에서 넣은 약속을 고정한다.
- 질문은 항목 이름을 나열하는 대신, 후임자가 첫 주에 실제로 묻는 것을 묻는다.
  (화면 메뉴 경로·버튼, 결재선 끝단, 주말·공휴일 기준, 대결자, 정확한 폴더 경로, 반려 다발 구간)
- 12항목 구조와 신호 키는 그대로 두고 문구만 다듬는다(답변 저장 id가 항목키::신호키다).
- '관행상·유선 확인·별도 보고·규정대로 처리' 같은 표현은 그 문장을 짚어 되묻는다.
- 화면의 원클릭 칩은 이 앱이 모호하다고 지적하는 표현을 답례로 권하지 않는다.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import gap
from app.checklist import DIMENSIONS, VAGUE_PATTERNS

ROOT = Path(__file__).resolve().parent.parent


def test_twelve_dimensions_keep_their_signal_keys():
    """항목·신호 키는 답변 저장 id(`항목키::신호키`)라서 바뀌면 저장된 답이 끊긴다."""
    expected = {
        "scope": ["duty", "org", "period", "limit"],
        "routine": ["cycle", "deadline", "output", "channel"],
        "exception": ["case", "criteria", "escalation", "history"],
        "contacts": ["internal", "external", "channel", "role", "availability"],
        "systems": ["names", "access", "procedure", "secrets"],
        "rules": ["name", "article", "version"],
        "pending": ["items", "stage", "due"],
        "documents": ["path", "version", "owner"],
        "budget": ["contract", "budget", "settle"],
        "reporting": ["line", "format", "prebrief", "urgent"],
        "verify": ["how", "error", "approval"],
        "support": ["window", "alt", "schedule"],
    }
    assert [d.key for d in DIMENSIONS] == list(expected)
    for dim in DIMENSIONS:
        assert [s.key for s in dim.signals] == expected[dim.key]


def test_every_dimension_has_a_question_for_each_signal():
    for dim in DIMENSIONS:
        assert dim.base_question.strip(), dim.key
        for signal in dim.signals:
            question = dim.signal_questions.get(signal.key, "")
            assert question.strip(), f"{dim.key}::{signal.key} 질문이 비어 있음"


def test_questions_are_not_duplicated_across_the_bank():
    """같은 문장이 여러 항목에 붙으면 화면에서 같은 질문을 두 번 답하게 된다."""
    seen = {}
    for dim in DIMENSIONS:
        texts = [dim.base_question] + [dim.signal_questions[s.key] for s in dim.signals]
        for text in texts:
            assert text not in seen, f"{text[:40]}… — {seen.get(text)}와 중복"
            seen[text] = dim.key


def test_bank_asks_the_first_week_practical_details():
    """사용자가 직접 든 예시와, 현업에서 바로 막히는 지점이 질문에 남아 있어야 한다."""
    systems = DIMENSIONS[[d.key for d in DIMENSIONS].index("systems")]
    reporting = DIMENSIONS[[d.key for d in DIMENSIONS].index("reporting")]

    # ① 권한·승인 신청의 화면 경로와 버튼(사이트 주소도 함께)
    assert "버튼" in systems.base_question and "메뉴" in systems.base_question
    assert "사이트" in systems.base_question and "주소" in systems.base_question
    assert "메뉴" in systems.signal_questions["procedure"]
    assert "주소" in systems.signal_questions["names"]

    # ② 결재선이 어디까지 가는지(팀장 전결인지 부장님까지인지)
    assert "결재 권한" in reporting.base_question
    assert "부장님" in reporting.base_question
    assert "전결" in reporting.signal_questions["line"]
    # ③ 결재선만이 아니라 '마감 며칠 전까지 사전 보고' 타이밍
    assert "며칠 전" in reporting.base_question
    assert "며칠 전" in reporting.signal_questions["prebrief"]
    assert "사전" in reporting.guide

    joined = " ".join(
        [d.base_question for d in DIMENSIONS]
        + [q for d in DIMENSIONS for q in d.signal_questions.values()]
    )
    for phrase in ("주말", "공휴일", "대결자", "경로", "반려"):
        assert phrase in joined, phrase


def test_new_vague_phrases_are_questioned_with_the_sentence_quoted():
    """실무에서 흔한 '알맹이 없는' 표현 — 그 문장을 그대로 짚어 되물어야 한다."""
    draft = (
        "## 3. 예외\n- 반려 건은 관행상 팀장님이 봐 주십니다\n"
        "## 4. 연락처\n- 협력사 일정은 유선 확인합니다\n"
        "## 10. 보고\n- 처리 결과는 별도 보고합니다\n"
        "## 6. 규정\n- 요금 문의는 규정대로 처리하면 됩니다\n"
    )
    analysis = gap.assess(draft)
    questions = [q for q in analysis["questions"] if q["source"] == "vague"]
    asked = " ".join(q["question"] for q in questions)

    assert "관행상" in asked, asked
    assert "유선 확인" in asked, asked
    assert "별도 보고" in asked, asked
    assert any(q["evidence"].startswith("- ") for q in questions)
    # 되묻는 내용이 표현마다 달라야 한다(같은 문장을 돌려 쓰지 않는다)
    assert len({q["question"] for q in questions}) == len(questions)


def test_vague_phrase_gets_a_specific_follow_up():
    """'유선 확인'은 누구에게·어떤 번호로·기록은 어디에 남기는지까지 물어야 쓸모가 있다."""
    analysis = gap.assess("## 4. 연락처\n- 일정 변경은 유선 확인합니다\n")
    vague = [q for q in analysis["questions"] if q["source"] == "vague"]
    assert vague
    text = vague[0]["question"]
    assert "번호" in text and "남기" in text

    관행 = gap.assess("## 3. 예외\n- 반려 건은 관행상 처리합니다\n")
    text = [q["question"] for q in 관행["questions"] if q["source"] == "vague"][0]
    assert "근거" in text


def test_vague_patterns_cover_the_new_phrases():
    patterns = " ".join(pattern for pattern, _reason in VAGUE_PATTERNS)
    assert "관행" in patterns
    assert "유선" in patterns
    assert "별도" in patterns
    assert "규정" in patterns
    assert "정기적" in patterns


def test_imprecise_cadence_gets_a_weekday_and_date_question():
    """'정기적으로·수시로'만 있으면 매주 무슨 요일, 매월 며칠인지 콕 집어 묻는다."""
    analysis = gap.assess("## 2. 정기 업무\n- 시설 점검 결과를 정기적으로 확인합니다\n")
    vague = [q for q in analysis["questions"] if q["source"] == "vague"]
    assert vague, "정기적(으로)만 있는 줄은 주기 질문 대상이다"
    text = vague[0]["question"]
    assert "무슨 요일" in text and "며칠" in text and "몇 월" in text
    assert "정기적" in text


@pytest.mark.parametrize("line", [
    "- 매주 화요일 10시에 시설 점검 결과를 확인합니다",
    "- 매월 3영업일까지 점검 결과를 팀장에게 보고합니다",
])
def test_precise_cadence_is_not_questioned(line):
    analysis = gap.assess("## 2. 정기 업무\n" + line + "\n")
    vague = [q for q in analysis["questions"] if q["source"] == "vague"]
    assert not vague, line


def test_reporting_asks_for_pre_brief_timing():
    """결재선이 적혀 있어도 '마감 며칠 전까지 사전 보고'는 따로 물어야 한다."""
    draft = "## 10. 보고\n- 월간 보고는 팀장 전결 후 본부장님께 올립니다\n"
    analysis = gap.assess(draft)
    question = next(q for q in analysis["questions"] if q["id"] == "reporting::prebrief")
    assert "며칠 전" in question["question"] and "사전" in question["question"]
    assert "부장님" in question["question"]

    # 사전 보고 시점이 적혀 있으면 그 신호는 채워진 것으로 본다
    filled = draft + "- 금액 100만원이 넘으면 마감 3영업일 전까지 부장님 사전 검토를 받습니다\n"
    coverage = next(c for c in gap.assess(filled)["coverage"] if c["key"] == "reporting")
    assert "prebrief" in [hit["key"] for hit in coverage["hits"]]


def test_quick_answer_chips_follow_the_dimensions_and_avoid_vague_answers():
    """칩은 항목별 실무 답변 예시여야 하고, 모호한 답을 권하면 안 된다."""
    source = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S)      # 주석에 남은 과거 칩 이름은 빼고 본다
    block = code.split("QUICK_ANSWERS_BY_DIMENSION", 1)[1].split("};", 1)[0]
    for dim in DIMENSIONS:
        assert re.search(rf"\b{dim.key}:", block), f"{dim.key} 칩이 없음"
    assert "사내 문서·폴더 참고" not in code
    assert "구두 인계 예정" not in code
    # 뒷부분 공통 칩 두 개는 남는다
    assert "QUICK_ANSWERS_COMMON" in code


# ── 2026-12-09 밤 보강: '특이사항 발생 시'·'관련자 공유/배포'와 실무 질문 4가지 ──
# 사용자가 직접 정한 기준: 두 표현은 되묻되, 같은 자리에 이미 기준(%, 원, 일, 건)이나
# 양식명(보고서·서식·양식), 수신·참조 명단과 파일 형식이 적혀 있으면 묻지 않는다.
# '요청 시 / 필요 시 대응'은 사용자가 "넘어가도 된다"고 정했으므로 묻지 않는다.

def _vague_questions(draft):
    return [q for q in gap.assess(draft)["questions"] if q["source"] == "vague"]


def test_special_note_asks_for_criteria_form_and_route():
    vague = _vague_questions("## 3. 예외·돌발\n- 특이사항 발생 시 팀장님께 보고합니다\n")
    assert vague, "특이사항 발생 시 — 무엇을 특이사항으로 보는지·어떤 양식인지 물어야 한다"
    text = vague[0]["question"]
    assert "기준" in text and "양식" in text and "경로" in text
    assert "특이사항" in text          # 문제 문장을 그대로 인용해 되묻는다


@pytest.mark.parametrize("draft", [
    "- 특이사항이 발생하면(금액 변동 10% 이상) 팀장님께 보고합니다",
    "- 특이사항 발생 시 정해진 보고서 양식으로 보고합니다",
    "- 이상이 있을 경우 3건 이상이면 즉시 보고합니다",
    "- 특이사항 발생 시 팀장님께 보고합니다\n- 보고 기준: 금액 변동 10% 이상, 일정 3일 지연",
])
def test_special_note_is_skipped_when_criteria_or_form_is_already_written(draft):
    """이미 기준(수치)·양식명이 같은 문장이나 인접 줄에 있으면 중복 질문하지 않는다."""
    assert not _vague_questions("## 3. 예외·돌발\n" + draft + "\n")


def test_related_share_asks_for_cc_list_format_and_title():
    vague = _vague_questions("## 10. 보고\n- 처리 결과는 관련자 공유합니다\n")
    assert vague, "관련자 공유 — 수신·참조(CC)·파일 형식을 물어야 한다"
    text = vague[0]["question"]
    assert "참조(CC)" in text and "PDF" in text and "제목" in text
    assert "관련자 공유" in text


def test_related_share_is_skipped_when_recipients_and_format_are_written():
    ok = ("## 10. 보고\n- 처리 결과는 수신 팀장, 참조 재무팀·계약팀 메일링 그룹으로 PDF 변환해 공유 및 배포합니다\n")
    assert not _vague_questions(ok)


@pytest.mark.parametrize("line", [
    "- 요청 시 대응합니다",
    "- 요청 시 처리하고 필요 시 대응합니다",
    "- 필요시 담당 부서와 협의해 처리합니다",
])
def test_request_or_need_response_is_not_questioned(line):
    """사용자가 '넘어가도 된다'고 정한 표현 — 모호 표현 질문을 만들지 않는다."""
    assert not _vague_questions("## 3. 예외·돌발\n" + line + "\n")


def test_plain_status_check_is_not_mistaken_for_a_special_note():
    """'이상 여부 확인'처럼 정상적인 상태 점검 문구는 특이사항 표현으로 보지 않는다."""
    assert not _vague_questions("## 2. 정기 업무\n- 정기 시설 점검 결과의 이상 여부를 확인 후 고객에게 안내합니다\n")


def test_bank_asks_the_new_practical_details():
    dims = {d.key: d for d in DIMENSIONS}
    pending = dims["pending"]
    assert "공이 누구에게" in pending.base_question
    assert "공이 누구에게" in pending.signal_questions["stage"]
    assert "회신을 기다리는 건" in pending.signal_questions["stage"]
    assert "메일·공문 제목" in pending.signal_questions["stage"]

    routine = dims["routine"]
    assert "수동으로 제외" in routine.signal_questions["channel"]
    assert "보정" in routine.signal_questions["channel"]
    assert "뽑" in routine.base_question

    reporting = dims["reporting"]
    assert "참조(CC)" in reporting.signal_questions["format"]
    assert "PDF" in reporting.signal_questions["format"]
    assert "메일링 그룹" in reporting.signal_questions["format"]
    assert "꼼꼼히 보는" in reporting.signal_questions["line"]
    assert "전년 대비 증감" in reporting.signal_questions["line"]


def test_vague_guards_point_at_patterns_that_exist():
    """건너뛰기 규칙의 키는 실제 모호 표현이어야 한다(정규식을 고치다 어긋나면 조용히 죽는다)."""
    from app.checklist import VAGUE_GUARDS
    patterns = {pattern for pattern, _reason in VAGUE_PATTERNS}
    assert set(VAGUE_GUARDS) <= patterns
    assert set(VAGUE_GUARDS) >= {p for p in patterns if "특이" in p or "관련자" in p}


def test_sentence_level_questions_survive_the_question_cap():
    """빈틈 질문이 많은 초안에서도 인계자가 쓴 문장을 짚는 질문은 잘리지 않는다.

    2026-12-09 사용자 건의: '특이사항 발생 시 보고'·'관련자 공유' 문장을 넣으면
    화면에서 바로 그 되묻기가 떠야 한다(빈틈 질문 16개에 밀려 사라지면 안 된다).
    """
    draft = (
        "# 인수인계서\n## 업무 개요\n- 계약 변경 접수를 담당합니다\n"
        "## 일상·정기 업무\n- 매월 3영업일까지 결과를 올립니다\n"
        "## 예외·돌발\n- 특이사항 발생 시 팀장님께 보고합니다\n"
        "## 진행 중 현안\n- A사 회신을 기다립니다\n"
        "## 보고·승인\n- 처리 결과는 관련자 공유 및 배포합니다\n"
    )
    questions = gap.assess(draft)["questions"]
    vague = [q for q in questions if q["source"] == "vague"]
    assert len(vague) >= 2
    assert any("특이사항" in q["question"] for q in vague)
    assert any("관련자 공유" in q["question"] for q in vague)
    # 빈틈 질문 자리는 그대로 두고 문장 되묻기를 더한다
    assert len(questions) <= 20


def test_special_note_and_share_land_in_the_right_dimension():
    """문장만 보고 항목을 추정하면 '팀장'(→연락처), '공유'(→문서 위치)로 잘못 붙는다.

    화면 카드 제목이 틀리면 인계자는 다른 항목을 고치라는 말로 읽는다.
    """
    draft = ("## 3. 예외\n- 특이사항 발생 시 팀장님께 보고합니다\n"
             "## 10. 보고\n- 처리 결과는 관련자 공유 및 배포합니다\n")
    vague = {q["dimension"]: q for q in gap.assess(draft)["questions"] if q["source"] == "vague"}
    assert "exception" in vague, list(vague)
    assert "reporting" in vague, list(vague)


def test_concrete_special_note_line_still_counts_as_content():
    """기준·양식이 적힌 특이사항 줄은 '모호한 줄'로 몰리지 않고 항목 신호도 채운다.

    (2026-12-09 라이브 확인에서 이 줄 때문에 '산출물·양식'·'긴급 보고' 질문이
     이미 적힌 내용을 다시 묻던 것을 고쳤다)
    """
    draft = ("## 2. 정기 업무\n"
             "- 특이사항이 발생하면(금액 변동 10% 이상) 정해진 보고서 양식으로 즉시 팀장님께 보고합니다\n")
    coverage = {c["key"]: c for c in gap.assess(draft)["coverage"]}
    assert "output" in [hit["key"] for hit in coverage["routine"]["hits"]]
    assert "urgent" in [hit["key"] for hit in coverage["reporting"]["hits"]]
