"""4단계: 내보내기 문서 만들기.

결과물은 두 가지다.
1. 정리된 인수인계서 — 표준 12개 항목 순서로 초안 내용 + 질문에 대한 답변을 모아 놓은 문서
2. 아직 답하지 못한 질문 목록 — 후임자가 첫 주에 직접 확인해야 할 목록

문서 모양은 '표 중심 인수인계서'다. 글머리 기호만 늘어선 줄글 대신, 항목마다 표로 정리해
후임자가 훑어 읽을 수 있게 한다.
- 초안에서 온 내용은 `| 순번 | 내용 |` 표로 낸다.
- .docx/.hwpx 표는 칸 수가 같은 행끼리 묶어 머리말 행 + `| --- |` 구분선이 있는 표로 낸다.
  머리말 행이 없는 표에는 '구분 / 내용' 같은 기본 머리말을 붙인다.
- 질문에 대한 답변은 `| 확인 항목 | 답변 |` 표로 낸다. 같은 답이 달린 질문은 한 칸에 모아
  답을 한 번만 적는다.
- 표 칸 안의 줄바꿈·글머리 기호는 `<br>`로 바꿔, 표 문법(칸 구분 `|`)이 깨지지 않게 한다.

초안 원문은 지워지지 않는다. 항목을 옮겨 담지 못한 문장은 '부록: 초안 원문'에 그대로 남겨,
자동 정리가 내용을 잃어버리는 사고를 막는다. 결재란·서명란 같은 문서 서식 행은 내용이
아니므로 항목에도 '부록 A'에도 넣지 않는다(원문은 '부록 B'에 보존).
"""

from __future__ import annotations

import re
from datetime import datetime
from math import floor

from .checklist import DIMENSIONS
from .draftparse import (
    META_LINE_RE,
    best_dimension,
    cells,
    dimension_scores,
    field_dimension,
    form_meta,
    looks_like_header,
    segments,
    split_blocks,
    synthetic_header,
)
from .terms import DISCLAIMER as TERMS_DISCLAIMER


#: 초안의 제목(섹션)을 표준 항목으로 옮기는 힌트. 제목이 있으면 그 아래 문장은
#: 제목의 항목으로 보내는 것이 신호 추정보다 정확하다.
HEADING_HINTS = (
    ("인수인계 후", "support"), ("지원", "support"),
    ("검증", "verify"), ("확인 방법", "verify"), ("점검", "verify"),
    ("보고", "reporting"), ("승인", "reporting"), ("결재", "reporting"),
    ("예산", "budget"), ("정산", "budget"), ("계약", "budget"),
    ("문서", "documents"), ("자료", "documents"), ("파일", "documents"),
    ("현안", "pending"), ("미결", "pending"), ("진행", "pending"),
    ("규정", "rules"), ("약관", "rules"), ("법규", "rules"),
    ("시스템", "systems"), ("계정", "systems"), ("권한", "systems"),
    ("연락처", "contacts"), ("협력", "contacts"), ("유관", "contacts"),
    ("예외", "exception"), ("돌발", "exception"), ("민원", "exception"),
    ("정기", "routine"), ("일상", "routine"), ("반복", "routine"),
    ("업무 개요", "scope"), ("담당 업무", "scope"), ("개요", "scope"),
)

#: 초안에 이렇게 적힌 줄은 '업무 서술'로 보아 업무 개요로 보낸다.
SCOPE_FALLBACK_RE = re.compile(r"(접수|처리|담당|관리|등록|회신|안내|작성|보고|검토)")

NUMBERED_HEADING_RE = re.compile(r"^\d+[).]\s+(?=\S)")

#: 표 칸 안에서 글머리 기호가 이어질 때 줄을 나누는 표시
BULLET_SPLIT_RE = re.compile(r"\s*•\s*")


def _heading_dimension(line: str):
    heading = line.lstrip("#").strip()
    for needle, key in HEADING_HINTS:
        if needle in heading:
            return key
    return None


def _is_heading(line: str) -> bool:
    return bool(line.startswith("#")
                or NUMBERED_HEADING_RE.match(line)
                or re.match(r"^[□■○●▸▶]\s*\S", line))


def _pct(ratio) -> int:
    """비율(0~1)을 정수 % 로 바꿔다. 2단계 요약 스트립(Math.round)과 같은 규칙이다.

    `int(ratio * 100)` 은 0.29 를 28 로 잘라 내 화면(29%)과 문서(28%)가 1%p 어긋난다.
    화면과 문서가 같은 숫자를 보여 주도록 반울림으로 맞춘다.
    """
    try:
        value = float(ratio or 0)
    except (TypeError, ValueError):
        value = 0.0
    return int(floor(value * 100 + 0.5))


def _clean(value) -> str:
    """한 줄짜리 문장으로 다듬는다(표 칸 안에서 줄바꿈이 표 문법을 깨지 않게)."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _cell(value, multiline: bool = True) -> str:
    """표 한 칸에 넣을 문자열로 다듬는다.

    - `|`는 표 칸 구분자와 겹치므로 `/`로 바꾼다.
    - 줄바꿈과 이어 붙은 글머리 기호(`• …• …`)는 `<br>`로 바꿔 한 칸 안에서 줄을 나눈다.
    """
    text = str(value or "").strip()
    if multiline:
        text = text.replace("\r\n", "\n")
        text = re.sub(r"\n+", "<br>", text)
        text = BULLET_SPLIT_RE.sub("<br>• ", text)
        text = re.sub(r"^(<br>)+", "", text)
        text = re.sub(r"[ \t]+", " ", text)
    else:
        text = _clean(text)
    return text.replace("|", "/")


def _classify(draft: str) -> tuple:
    """초안을 항목별 항목 목록으로 나눈다.

    돌려주는 값: ({항목키: [항목…]}, [항목을 정하지 못한 항목…])
    항목은 {'kind': 'text'|'table'|'caption', …} 이고, 초안에 나온 순서를 지킨다.
    """
    assigned: dict = {dim.key: [] for dim in DIMENSIONS}
    unassigned: list = []
    current = None       # 제목으로 정해진 항목
    caption = None       # 다음 항목에 붙일 표·절 제목

    def push(key: str, item: dict) -> None:
        nonlocal caption
        bucket = assigned[key] if key else unassigned
        if caption:
            bucket.append({"kind": "caption", "text": caption})
            caption = None
        bucket.append(item)

    for kind, payload in segments(draft):
        if kind == "table":
            blocks = split_blocks([cells(line) for line in payload])
            for block in blocks:
                scores: dict = {}
                for row in block:
                    row_text = " | ".join(cell for cell in row if cell)
                    for key, value in dimension_scores(row_text).items():
                        scores[key] = scores.get(key, 0) + value
                key, score = best_dimension(scores)
                if score <= 1:
                    # 신호가 약하면 현장 낱말 힌트로 보낸다(자재·공기구 → 일상, 안전·단전 → 예외).
                    key = field_dimension(" | ".join(cell for row in block for cell in row if cell)) or key
                if current:
                    key = current
                if max(len(row) for row in block) == 1:
                    # 한 칸짜리 표는 표로 그리지 않고 본문 줄로 옮긴다(칸 하나짜리 표는 읽기만 나쁘다).
                    for row in block:
                        push(key, {"kind": "text", "text": row[0]})
                    continue
                push(key, {
                    "kind": "table",
                    "rows": block,
                    "has_header": looks_like_header(block[0]),
                })
            continue

        line = payload
        if _is_heading(line):
            hint = _heading_dimension(line)
            current = hint
            if not hint and NUMBERED_HEADING_RE.match(line):
                # 항목을 정하지 못한 절 제목은 버리지 않고 다음 표·문장의 제목으로 붙인다.
                title = NUMBERED_HEADING_RE.sub(" ", line, count=1).strip()
                caption = title or None
            continue
        if line.upper().startswith("TODO") or META_LINE_RE.match(line):
            continue

        text = re.sub(r"^[-•·]\s*", "", line)
        if current:
            key = current
        else:
            key, score = best_dimension(dimension_scores(text))
            if score <= 1:
                key = field_dimension(text) or key
            if not key and SCOPE_FALLBACK_RE.search(text):
                key = "scope"
        push(key, {"kind": "text", "text": text})

    return assigned, unassigned


def _table_lines(block: dict) -> list:
    """표 한 덩어리를 마크다운 표 줄로 만든다(머리말 행 + 구분선 + 값 행)."""
    rows = block["rows"]
    width = max(len(row) for row in rows)
    if block["has_header"]:
        header, body = rows[0], rows[1:]
    else:
        header, body = list(synthetic_header(width)), rows

    lines = ["| " + " | ".join(_cell(cell) for cell in header) + " |"]
    lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
    for row in body:
        padded = [cell for cell in row] + [""] * (width - len(row))
        lines.append("| " + " | ".join(_cell(cell) for cell in padded) + " |")
    return lines


def _text_table(texts: list, start: int = 1) -> list:
    """본문 줄들을 `| 순번 | 내용 |` 표로 만든다(줄글 대신 표로 훑어 읽게)."""
    lines = ["| 순번 | 내용 |", "| --- | --- |"]
    for offset, text in enumerate(texts):
        lines.append(f"| {start + offset} | {_cell(text)} |")
    return lines


def _render_items(markdown: list, items: list) -> None:
    """한 항목의 내용(제목·표·본문)을 마크다운으로 낸다. 덩어리마다 빈 줄 하나."""
    buffer: list = []
    number = 1

    def flush_text() -> None:
        nonlocal buffer, number
        if not buffer:
            return
        markdown.extend(_text_table(buffer, number))
        markdown.append("")
        number += len(buffer)
        buffer = []

    for item in items:
        if item["kind"] == "text":
            buffer.append(item["text"])
            continue
        flush_text()
        if item["kind"] == "caption":
            markdown.append(f"**{_clean(item['text'])}**")
            markdown.append("")
        elif item["kind"] == "table":
            markdown.extend(_table_lines(item))
            markdown.append("")
    flush_text()

    if not markdown or markdown[-1] != "":
        markdown.append("")


def _group_answers(questions: list) -> list:
    """같은 답이 달린 질문끼리 묶는다(답은 한 번만 적고, 질문은 한 칸에 모은다)."""
    groups: list = []
    index: dict = {}
    for question in questions:
        answer = str(question.get("answer") or "").strip()
        if not _clean(answer):
            continue
        # 묶는 기준은 공백을 접은 문장, 실제로 적는 값은 줄바꿈을 살린 원문
        key = _clean(answer).casefold()
        if key in index:
            groups[index[key]][1].append(question)
        else:
            index[key] = len(groups)
            groups.append([answer, [question]])
    return groups


def _render_answers(markdown: list, questions: list) -> None:
    """질문·답변을 `| 확인 항목 | 답변 |` 표로 낸다."""
    if not questions:
        return
    markdown.append("**추가 확인한 내용**")
    markdown.append("")
    markdown.append("| 확인 항목 | 답변 |")
    markdown.append("| --- | --- |")
    for answer, group in _group_answers(questions):
        if len(group) == 1:
            asked = _cell(group[0].get("question"))
        else:
            # 같은 답이 달린 질문은 한 칸에 모아 답을 한 번만 적는다.
            asked = "<br>".join(f"· {_cell(question.get('question'))}" for question in group)
        markdown.append(f"| {asked} | {_cell(answer)} |")
    markdown.append("")


def _render_open_questions(markdown: list, questions: list) -> None:
    if not questions:
        return
    markdown.append("**확인 필요**")
    markdown.append("")
    markdown.append("| 확인할 질문 | 왜 필요한가 |")
    markdown.append("| --- | --- |")
    for question in questions:
        markdown.append(f"| {_cell(question.get('question'))} | {_cell(question.get('why'))} |")
    markdown.append("")


def build(meta: dict, draft: str, analysis: dict, terms: dict | None = None,
          image_note: str = "", image_count: int = 0) -> tuple:
    """(마크다운, 일반텍스트)를 돌려준다."""
    meta = dict(meta or {})
    questions = (analysis or {}).get("questions", [])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 화면에서 비워 둔 문서 정보는 초안 머리말(인계자·소속·기간 …)에서 채운다.
    derived = form_meta((draft or "").split("\n"))
    for key in ("author", "successor", "team", "period"):
        if not str(meta.get(key) or "").strip() and derived.get(key):
            meta[key] = derived[key]

    assigned, unassigned = _classify(draft or "")

    md = []
    md.append(f"# 인수인계서 — {meta.get('team') or '업무 인수인계'}")
    md.append("")
    md.append("| 항목 | 내용 |")
    md.append("| --- | --- |")
    for label, key in (("인계자", "author"), ("인수자", "successor"), ("부서·직무", "team"),
                       ("인수인계 기간", "period"), ("작성 기준", "base")):
        value = _clean(meta.get(key))
        if not value:
            # 비워 둔 칸은 빈칸으로 두지 않는다('인수인계 기간'이 비어 보이던 문제).
            value = "(미정)" if key == "successor" else "(미입력)"
        md.append(f"| {label} | {_cell(value, multiline=False)} |")
    md.append(f"| 문서 생성 | {now} · 인수인계서 AI 프로토타입(가상 데모) |")
    md.append("")

    summary = (analysis or {}).get("summary", {})
    stats = (analysis or {}).get("stats", {})
    md.append("## 문서 완성도 요약")
    md.append("")
    md.append("| 구분 | 값 |")
    md.append("| --- | --- |")
    md.append(f"| 초안 기준 커버리지 | **{_pct(summary.get('draft_score', 0))}%** |")
    md.append(f"| 답변 반영 커버리지 | **{_pct(summary.get('effective_score', 0))}%** |")
    md.append(f"| 항목 점검 | 충실 {summary.get('covered', 0)}개 · 일부 {summary.get('partial', 0)}개 "
              f"· 비어 있음 {summary.get('missing', 0)}개 (총 {summary.get('dimensions', 12)}개) |")
    md.append(f"| 질문 진행 | {stats.get('total', 0)}개 중 답변 {stats.get('answered', 0)}개 "
              f"· 건너뜀 {stats.get('skipped', 0)}개 · 미답변 {stats.get('unanswered', 0)}개 |")
    md.append("")

    image_note = (image_note or "").strip()
    if image_count or image_note:
        md.append("## 그림 속 내용 보완")
        md.append("")
        md.append("| 구분 | 내용 |")
        md.append("| --- | --- |")
        if image_count:
            md.append(f"| 감지된 그림 | 문서에서 그림 {image_count}장이 감지되었습니다. |")
        if image_note:
            md.append("| 인계자 확인 | 그림 속 표기·글자는 자동으로 읽지 않았고, 인계자가 확인해 적었습니다. |")
            md.append(f"| 보완 메모 | {_cell(image_note)} |")
        else:
            md.append("| 보완 메모 | 그림 속 내용은 아직 보완되지 않았습니다. 후임자가 직접 확인해야 합니다. |")
        md.append("")

    for index, dim in enumerate(DIMENSIONS, start=1):
        md.append(f"## {index}. {dim.label}")
        md.append("")
        items = assigned.get(dim.key) or []
        if items:
            _render_items(md, items)
        else:
            md.append("- (초안에 해당 항목이 없습니다)")
            md.append("")

        answers = [q for q in questions
                   if q.get("dimension") == dim.key and q.get("status") == "answered"]
        _render_answers(md, answers)

        open_questions = [q for q in questions
                          if q.get("dimension") == dim.key and q.get("status") == "unanswered"]
        _render_open_questions(md, open_questions)

    pending = [q for q in questions if q.get("status") == "unanswered"]
    md.append("## 아직 답하지 못한 질문 목록")
    md.append("")
    if pending:
        md.append("후임자가 첫 주에 직접 확인해야 할 항목입니다.")
        md.append("")
        md.append("| # | 항목 | 질문 | 왜 필요한가 |")
        md.append("| --- | --- | --- | --- |")
        for number, q in enumerate(pending, start=1):
            md.append(f"| {number} | {_cell(q.get('dimension_label', ''))} "
                      f"| {_cell(q.get('question', ''))} | {_cell(q.get('why', ''))} |")
    else:
        md.append("없습니다. 모든 질문에 답변이 등록되었습니다.")
    md.append("")

    if terms and terms.get("matches"):
        md.append("## 검토한 근거 규정")
        md.append("")
        reg = terms.get("regulation", {})
        md.append(f"- 규정: {reg.get('name', '')} {('(' + reg.get('version_label', '') + ')') if reg.get('version_label') else ''}")
        if reg.get("source_url"):
            md.append(f"- 출처: {reg.get('source_url')}")
        md.append("")
        md.append("| 인수인계 문장 | 근거 후보 조문 | 위치 | 신뢰도 |")
        md.append("| --- | --- | --- | --- |")
        for item in terms["matches"]:
            primary = item["primary"]
            md.append(
                f"| {_cell(item['sentence'])} | {primary['article_no']} {primary['title']} "
                f"| {primary['printed_page']}쪽 | {primary['confidence']} |"
            )
        md.append("")
        md.append(f"> {TERMS_DISCLAIMER}")
        md.append("")

    if unassigned:
        md.append("## 부록 A. 초안 원문 중 항목을 정하지 못한 문장")
        md.append("")
        _render_items(md, unassigned)

    md.append("## 부록 B. 초안 원문 (가공 없이 보존)")
    md.append("")
    md.append("```")
    md.append((draft or "").strip())
    md.append("```")
    md.append("")
    md.append("---")
    md.append(f"생성: {now} · 인수인계서 AI 프로토타입 (공개 자료·가상 데이터로만 작성)")

    markdown = "\n".join(md)
    return markdown, to_plain(markdown)


def to_plain(markdown: str) -> str:
    out = []
    for line in markdown.split("\n"):
        if line.startswith("```"):
            continue
        if line.startswith("#"):
            text = line.lstrip("#").strip()
            out.append(text)
            out.append("-" * min(len(text), 40))
            continue
        if line.startswith("|"):
            table_cells = [c.strip() for c in line.strip("|").split("|")]
            if set("".join(table_cells)) <= set("-"):
                continue
            out.append("  ".join(table_cells))
            continue
        out.append(line.replace("**", "").replace("> ", "").replace("<br>", " / "))
    return "\n".join(out).strip() + "\n"


def filename(meta: dict) -> str:
    team = (meta or {}).get("team") or "인수인계서"
    safe = re.sub(r"[^0-9A-Za-z가-힣]+", "_", team).strip("_") or "인수인계서"
    return f"{safe}_인수인계서_{datetime.now().strftime('%Y%m%d')}"
