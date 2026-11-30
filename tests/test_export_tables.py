"""4단계 내보내기 — 표·중복 답변·분류 손질 테스트.

사용자가 .docx 인수인계서(표 중심)를 올렸을 때 실제로 나온 문제를 그대로 재현한다.
1) 표 행이 `- | 셀 | 셀 |` 목록으로 나가 표가 깨지던 문제
2) 같은 항목에서 두 질문에 같은 답이 달렸을 때 답이 두 번 반복되던 문제
3) 결재란·서명란이 '6. 근거 규정·약관'이나 '부록 A'로 들어가던 문제
4) 임시검수·중정비입고·소모품 불출 같은 현장 업무가 '9. 예산·계약·정산'으로 가던 문제
5) '인수인계 기간'이 비었을 때 표 칸이 빈칸으로 남던 문제
"""

from __future__ import annotations

from app import export, gap

#: .docx 표를 파서가 편 그대로의 초안(가상 데이터).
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


def _section(markdown: str, heading: str) -> str:
    """`## 9. 예산·계약·정산` 처럼 한 항목의 본문만 잘라 낸다."""
    start = markdown.index(heading)
    rest = markdown[start + len(heading):]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


def _analysis(questions=None):
    return {"questions": questions or [], "summary": {}, "stats": {}}


def test_table_rows_become_markdown_table_with_separator():
    import re

    markdown, _plain = export.build({"team": "전동차 검수"}, RAIL_DRAFT, _analysis())
    body = markdown.split("## 부록 B")[0]

    assert not re.search(r"^- \| ", body, re.M), "표 행이 목록 항목(- | … |)으로 나가면 표가 깨진다"
    assert "| 편성번호 | 검수종류 | 작업위치 | 진행상태 | 비고 (특이사항) |" in body
    assert "| --- | --- | --- | --- | --- |" in body
    assert "| 341편성 | 임시검수 | 유치선 7번선 | 완료 |" in body


def test_table_header_comes_right_above_its_rows():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    lines = markdown.split("\n")
    start = lines.index("| 구 분 | 인계 및 중점 점검 세부 내용 |")
    assert lines[start + 1] == "| --- | --- |"
    assert lines[start + 2].startswith("| 325편성(월상검수 잔여) |")


def test_table_without_header_gets_readable_default_header():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    body = markdown.split("## 부록 B")[0]
    # 소모품·공기구 표는 머리말 행이 없다 → 구분/내용 머리말을 붙인다
    assert "| 구분 | 내용 |" in body
    assert "| 주요 소모품불출 내역 | • 판토그래프 습판 2조(312편성 교체), 제동제륜자 4개(325편성 교체) |" in body


def _table_blocks(markdown: str) -> list:
    """문서 안의 표를 [(머리말 줄, [행 줄…]), …] 로 모은다(코드 블록 제외)."""
    blocks, current, in_code = [], [], False
    for line in markdown.split("\n"):
        if line.startswith("```"):
            in_code = not in_code
            current = []
            continue
        if in_code:
            continue
        if line.startswith("|"):
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _cell_count(line: str) -> int:
    return len(line.strip().strip("|").split("|"))


def test_single_column_table_becomes_body_text():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    body = markdown.split("## 부록 B")[0]
    # 한 칸짜리 표는 '| 순번 | 내용 |' 본문 표 안의 한 줄로 들어간다
    assert "| 1 | • [작업장 안전]" in body
    assert "<br>• [전차선 단전]" in body
    assert not any(line.startswith("| • ") for line in body.split("\n"))


def test_approval_and_signature_rows_are_not_classified():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    body = markdown.split("## 부록 B")[0]

    assert "홍길동 (인)" not in body
    assert "부록 A" not in markdown, "결재·서명 행이 '항목을 정하지 못한 문장'으로 밀리면 안 된다"
    rules = _section(markdown, "## 6. 근거 규정·약관")
    assert "결재" not in rules
    # 원문은 부록 B에 그대로 남는다
    assert "홍길동 (인)" in markdown


def test_field_and_consumable_items_stay_out_of_budget_section():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    budget = _section(markdown, "## 9. 예산·계약·정산")
    for word in ("임시검수", "중정비입고", "소모품", "전차선", "검수고"):
        assert word not in budget, f"현장 업무 낱말 '{word}'이 예산·계약 항목으로 분류됐다"
    # 사라진 것이 아니라 다른 항목에 들어가 있어야 한다
    body = markdown.split("## 부록 B")[0]
    assert "임시검수" in body and "중정비입고" in body and "전차선 단전" in body


def test_numbered_table_titles_are_kept_as_captions():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    assert "**금일 편성별 작업 및 입·출고 현황**" in markdown
    assert "**자재 불출 및 공기구·계측기 인계 현황**" in markdown


def test_duplicate_answers_in_one_section_are_written_once():
    questions = [
        {"id": "routine::deadline", "dimension": "routine", "dimension_label": "일상·정기 업무",
         "question": "정기 업무의 정확한 마감일을 적어 주세요.", "answer": "매월 3영업일까지 팀장에게 보고합니다.",
         "status": "answered", "why": "", "priority": "high"},
        {"id": "routine::channel", "dimension": "routine", "dimension_label": "일상·정기 업무",
         "question": "결과물을 어느 시스템에 올리는지 적어 주세요.", "answer": "매월 3영업일까지 팀장에게 보고합니다.",
         "status": "answered", "why": "", "priority": "high"},
    ]
    markdown, _ = export.build({"team": "전동차 검수"}, RAIL_DRAFT, _analysis(questions))

    assert markdown.count("매월 3영업일까지 팀장에게 보고합니다.") == 1
    row = next(line for line in markdown.split("\n") if "정기 업무의 정확한 마감일" in line)
    assert "결과물을 어느 시스템에 올리는지" in row, "같은 답을 쓴 질문은 한 칸에 묶인다"
    assert "<br>· 결과물을 어느 시스템에 올리는지" in row
    assert _cell_count(row) == 2


def test_answers_are_exported_as_a_table_not_prose():
    questions = [
        {"id": "routine::deadline", "dimension": "routine", "dimension_label": "일상·정기 업무",
         "question": "정기 업무의 마감일은?", "answer": "매월 3영업일", "status": "answered",
         "why": "", "priority": "high"},
    ]
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis(questions))
    assert "| 확인 항목 | 답변 |" in markdown
    assert "| 정기 업무의 마감일은? | 매월 3영업일 |" in markdown
    assert "  → " not in markdown, "질문·답변이 '- 질문 → 답변' 줄글로 나가면 안 된다"


def test_answer_line_breaks_do_not_break_the_table():
    questions = [
        {"id": "exception::criteria", "dimension": "exception", "dimension_label": "예외·돌발 상황 대응",
         "question": "판단 기준은?",
         "answer": "금액이 50만원을 넘으면 팀장 승인.\n기간이 3일을 넘으면 본부장 보고.",
         "status": "answered", "why": "", "priority": "high"},
    ]
    markdown, plain = export.build({}, RAIL_DRAFT, _analysis(questions))
    row = next(line for line in markdown.split("\n") if "판단 기준은?" in line)
    assert "<br>" in row
    assert _cell_count(row) == 2
    assert "팀장 승인" in row and "본부장 보고" in row
    assert "팀장 승인" in plain

def test_every_table_row_has_the_same_number_of_cells():
    questions = [
        {"id": "contacts::channel", "dimension": "contacts", "dimension_label": "연락처·협력 체계",
         "question": "연락처를 적어 주세요", "answer": "A업체 가나다 과장 010-1234-5678 | 문자 우선",
         "status": "answered", "why": "담당자 부재 시 업무가 멈춥니다", "priority": "high"},
        {"id": "verify::how", "dimension": "verify", "dimension_label": "검증·확인 방법",
         "question": "무엇과 대조하나요?", "answer": "", "status": "unanswered",
         "why": "틀렸을 때 정정 절차가 없습니다", "priority": "high"},
    ]
    markdown, _ = export.build({"team": "전동차 검수"}, RAIL_DRAFT, _analysis(questions))

    for block in _table_blocks(markdown):
        widths = {_cell_count(line) for line in block}
        assert len(widths) == 1, f"칸 수가 섞인 표가 있다: {block}"
        # 답변에 쓴 '|' 는 칸 구분자를 깨지 않게 '/'로 바뀐다
        assert "010-1234-5678 / 문자 우선" in markdown


def test_summary_is_a_compact_table():
    markdown, _ = export.build({}, RAIL_DRAFT, _analysis())
    summary = _section(markdown, "## 문서 완성도 요약")
    assert "| 구분 | 값 |" in summary
    assert "- 초안 기준 커버리지" not in summary
    assert "| 초안 기준 커버리지 |" in summary


def test_empty_handover_period_shows_placeholder():
    markdown, _ = export.build({"team": "전동차 검수"}, RAIL_DRAFT, _analysis())
    assert "| 인수인계 기간 | (미입력) |" in markdown


def test_empty_meta_is_filled_from_draft_header_rows():
    draft = "| 인계자 | 김하늘 대리 |\n| 인수자 | 이도윤 주임 |\n| 인수인계 기간 | 2026-12-01 ~ 2026-12-05 |\n"
    markdown, _ = export.build({"team": "고객지원팀"}, draft, _analysis())
    assert "| 인계자 | 김하늘 대리 |" in markdown
    assert "| 인수자 | 이도윤 주임 |" in markdown
    assert "| 인수인계 기간 | 2026-12-01 ~ 2026-12-05 |" in markdown


def test_form_values_win_over_draft_header_rows():
    draft = "| 인계자 | 김하늘 대리 |\n"
    markdown, _ = export.build({"author": "변지훈 사원", "team": "전동차 검수"}, draft, _analysis())
    assert "| 인계자 | 변지훈 사원 |" in markdown
    assert "김하늘 대리" not in markdown.split("## 부록 B")[0]


def test_gap_check_ignores_approval_rows_when_scoring():
    covered = gap.assess(RAIL_DRAFT)["coverage"]
    rules = next(row for row in covered if row["key"] == "rules")
    # 결재란의 '2026년 11월 30일' 표기를 규정 시행일로 오해해 채워진 것으로 세지 않는다
    assert rules["status"] == "missing"
