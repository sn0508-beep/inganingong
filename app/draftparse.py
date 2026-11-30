"""초안 텍스트를 항목 분류에 쓰기 좋은 단위로 나누는 도우미.

.docx/.hwpx 표는 파서가 `| 셀 | 셀 |` 한 줄로 펴 놓는다. 펴진 그대로 다루면

- 표의 머리말 행(편성번호·검수종류·…)과 값 행이 서로 다른 항목으로 흩어지고,
- 결재란·서명란처럼 내용이 아닌 문서 서식 행이 엉뚱한 항목이나 '부록 A'로 들어간다.

이 모듈은 그 두 가지를 한 곳에서 다룬다.

1. 표 행을 묶어 '표 한 덩어리'로 만든다(칸 수가 바뀌거나 서식 행이 끼면 새 표).
2. 인계자·결재·서명 같은 문서 서식 행을 걸러 내고, 그 안의 문서 정보는 따로 뽑아 쓴다.
3. 한 줄(또는 표 한 덩어리)이 어느 표준 항목에 가까운지 점수를 매긴다.

내보내기(export)와 빈틈 점검(gap)이 같은 판단을 쓰도록 판단 근거를 여기에 모아 둔다.
"""

from __future__ import annotations

import re

from .checklist import DIMENSIONS


#: 머리말/서식 줄 (인계자·인수자·작성일 등) — 내용 점검 대상이 아니다.
META_LINE_RE = re.compile(
    r"^-?\s*(인계자|인수자|소속|부서\s*/\s*직무|직무|작성일|인수인계\s*기간|파일명)\s*[:：]"
)

#: 문서 정보를 담은 머리말 행의 첫 칸 → 내보내기 문서 정보 키
META_ROW_KEYS = {
    "인계자": "author",
    "인수자": "successor",
    "소속": "team",
    "부서": "team",
    "부서·직무": "team",
    "직무": "team",
    "인수인계기간": "period",
}

#: 서명·결재란 표시 — 이런 행은 내용이 아니라 서식이다.
SIGNATURE_RE = re.compile(r"\(인\)|（인）|\(사인\)|\(서명\)|㊞|날인")

#: 결재란 머리말로 흔히 쓰는 낱말. 한 행에 둘 이상 있으면 서식 행으로 본다.
APPROVAL_WORDS = ("결재", "인계자", "인수자", "팀장", "대표자", "확인자", "승인자")

#: 표 머리말 행을 알아보는 낱말. 값 행에는 잘 쓰이지 않는다.
HEADER_WORDS = (
    "구분", "항목", "내용", "번호", "일시", "일자", "기간", "상태", "비고", "명칭",
    "위치", "담당", "부서", "역할", "주기", "마감", "산출물", "제목", "조항", "근거",
    "방법", "목록", "이름", "연락처", "금액", "종류", "건수", "순번", "단계", "대상",
    "성명", "소속", "직위", "현황", "세부",
)

#: 표에 머리말 행이 없을 때 붙이는 기본 머리말(칸 수별).
SYNTHETIC_HEADERS = {
    1: ("내용",),
    2: ("구분", "내용"),
    3: ("구분", "항목", "내용"),
    4: ("구분", "항목", "담당", "내용"),
}


def is_table_row(line: str) -> bool:
    return line.lstrip().startswith("|")


def cells(line: str) -> list:
    """`| a | b |` → ['a', 'b'] (양끝 파이프는 버린다)."""
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def is_form_row(row: list) -> bool:
    """결재란·서명란·문서 머리말처럼 '내용'이 아닌 표 행인지."""
    if any(SIGNATURE_RE.search(cell) for cell in row):
        return True
    if not any(cell for cell in row):
        return True
    first = _compact(row[0])
    if not first:
        return False
    if _meta_key(row[0]):
        return True
    if any(first.startswith(_compact(key)) for key in
           ("파일명", "문서번호", "작성자", "작성일", "근무교대")):
        return True
    approval = sum(1 for cell in row if _compact(cell) in APPROVAL_WORDS)
    return approval >= 2


def _meta_key(label: str) -> str:
    """머리말 행의 첫 칸이 문서 정보 항목이면 그 키를 돌려준다."""
    return META_ROW_KEYS.get(_compact(label).replace("/", ""), "")


def form_meta(lines: list) -> dict:
    """초안의 머리말 행·`- 인계자: …` 줄에서 문서 정보를 읽는다(비어 있을 때만 쓴다)."""
    found: dict = {}
    for raw in lines:
        line = (raw or "").strip()
        if not line:
            continue
        if is_table_row(line):
            row = cells(line)
            key = _meta_key(row[0]) if row else ""
            if key and len(row) > 1:
                value = row[1].strip()
                if value and value not in ("(미정)", "(미입력)", "-"):
                    found.setdefault(key, value)
            continue
        match = re.match(
            r"^[-•·]?\s*(인계자|인수자|소속|부서\s*/\s*직무|직무|인수인계\s*기간)\s*[:：]\s*(.+)$",
            line,
        )
        if match:
            key = _meta_key(match.group(1))
            value = match.group(2).strip()
            if key and value and value not in ("(미정)", "(미입력)", "-"):
                found.setdefault(key, value)
    return found


def looks_like_header(row: list) -> bool:
    """표의 첫 행이 머리말인지(값 행이면 기본 머리말을 새로 붙인다)."""
    filled = [cell for cell in row if cell]
    if len(filled) < 2:
        return False

    def headerish(cell: str) -> bool:
        text = cell.strip()
        if not text or len(text) > 20:
            return False
        if re.search(r"(다|요|함|음|것|바람|예정|요망)$", text):
            return False
        return any(word in _compact(text) for word in HEADER_WORDS)

    hits = sum(1 for cell in filled if headerish(cell))
    return hits >= max(2, (len(filled) + 1) // 2)


def synthetic_header(width: int) -> tuple:
    if width in SYNTHETIC_HEADERS:
        return SYNTHETIC_HEADERS[width]
    return ("구분",) + tuple(f"항목 {number}" for number in range(2, width)) + ("내용",)


def segments(draft: str) -> list:
    """초안을 ('table', [행…]) / ('line', 한 줄) 조각으로 나눈다(순서 유지)."""
    out: list = []
    for raw in (draft or "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if is_table_row(line):
            if out and out[-1][0] == "table":
                out[-1][1].append(line)
            else:
                out.append(("table", [line]))
        else:
            out.append(("line", line))
    return out


def split_blocks(rows: list) -> list:
    """연속된 표 행을 표 단위로 자른다(칸 수가 바뀌거나 서식 행이 끼면 끊는다)."""
    blocks: list = []
    current: list = []
    for row in rows:
        if is_form_row(row):
            if current:
                blocks.append(current)
                current = []
            continue
        if current and len(row) != len(current[0]):
            blocks.append(current)
            current = []
        if row:
            current.append(row)
    if current:
        blocks.append(current)
    return blocks


def dimension_scores(line: str) -> dict:
    """한 줄이 각 표준 항목에 얼마나 가까운지.

    (1) 항목별 신호 일치 개수, (2) 항목 이름에 쓰인 낱말이 줄에 있으면 가산 —
    '예산'이 든 줄은 예산 항목으로, '시스템'이 든 줄은 시스템 항목으로 보내기 위해서다.
    """
    scores: dict = {}
    for dim in DIMENSIONS:
        score = 0
        for signal in dim.signals:
            for pattern in signal.patterns:
                if re.search(pattern, line, re.IGNORECASE):
                    score += 1
                    break
        for part in dim.label.split("·"):
            part = part.strip()
            if len(part) >= 2 and part in line:
                score += 2
        if score:
            scores[dim.key] = score
    return scores


def best_dimension(scores: dict) -> tuple:
    """점수가 가장 높은 항목. 같은 점수면 표준 항목 순서가 앞선 쪽을 쓴다."""
    best, best_score = "", 0
    for dim in DIMENSIONS:
        score = scores.get(dim.key, 0)
        if score > best_score:
            best, best_score = dim.key, score
    return best, best_score

#: 항목 '신호'로는 잘 안 잡히지만 현장 인수인계서에 자주 나오는 낱말 → 담을 항목.
#: 신호(DIMENSIONS)와 분리해 둔 이유: 신호는 빈틈 점검 비율 계산에도 쓰이므로,
#: 여기에 낱말을 더하면 문서 완성도 점수가 같이 흔들린다. 이 힌트는 내보낼 때
#: "어느 항목에 담을까"를 정하는 데만 쓴다.
FIELD_HINTS = (
    ("routine", (r"자재|소모품|공기구|계측기|비품|불출", r"공구\s*(실|관리|반납)")),
    ("exception", (r"안전|단전|위험|접지|보호구", r"사고\s*예방|주의\s*사항|작업\s*전\s*확인")),
)


def field_dimension(text: str) -> str:
    """현장 업무 낱말이 있으면 그 낱말에 어울리는 항목을 돌려준다(없으면 빈 문자열)."""
    for key, patterns in FIELD_HINTS:
        if any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns):
            return key
    return ""
