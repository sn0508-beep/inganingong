"""2단계: 빈틈 점검과 후임자 관점 꼬리질문 생성.

동작 방식(규칙 기반, LLM 없이도 완전 동작)
1. 초안에서 제목·TODO 같은 뼈대 줄을 걷어내고 실제 내용만 남긴다.
2. 항목별 '신호'를 찾아 그 항목이 어디까지 채워졌는지 비율로 계산한다(0이면 비어 있음).
3. 비어 있거나 덜 채워진 신호마다 그 신호를 정확히 겨냥한 질문을 만든다.
   '예외 상황이 없습니다'가 아니라 '민원이 반복될 때 어디서 판단이 갈리는지'를 묻는다.
4. '상황에 따라', '담당자에게 문의' 같은 모호 표현은 그 문장을 인용해 되묻는다.
5. 답변한 질문은 그 신호를 채운 것으로 다시 계산해 '초안 대비 → 답변 반영' 커버리지를 보여 준다.
"""

from __future__ import annotations

import re

from .checklist import DIMENSIONS, DIMENSION_MAP, VAGUE_DIMENSIONS, VAGUE_GUARDS, VAGUE_PATTERNS
from .draftparse import META_LINE_RE, cells, is_form_row, is_table_row
from .llm import LLMClient

MAX_RULE_QUESTIONS = 16
#: 인계자가 쓴 그 문장을 그대로 짚는 '문장 단위 되묻기'는 빈틈 질문에 밀려 잘리지 않게
#: 최대 이만큼 자리를 남긴다(2026-12-09 사용자 건의: 특이사항·관련자 공유 문장을 넣으면 반드시 뜨게).
MAX_VAGUE_QUESTIONS = 4


def _content_lines(text: str) -> list:
    """제목(#)·TODO·(작성…) 같은 뼈대 줄과 머리말을 제외한 실제 내용 줄.

    .docx 표가 `| 셀 | 셀 |` 로 펴져 들어오므로, 결재란·서명란 같은 서식 행은
    내용이 아니라고 보고 점검에서도 덜어 낸다(내보내기와 같은 판단).
    """
    lines = []
    for raw in (text or "").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("TODO") or re.match(r"^\(작성", line):
            continue
        if META_LINE_RE.match(line):
            continue
        if is_table_row(line) and is_form_row(cells(line)):
            continue
        lines.append(line)
    return lines


def _sentences(lines: list) -> list:
    out = []
    for line in lines:
        for piece in re.split(r"(?<=[.다요음])\s+", line):
            piece = piece.strip(" -•·\t")
            if len(piece) >= 6:
                out.append(piece)
    return out


def _find_signal(text: str, patterns) -> str:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(0)
    return ""


def _signal_evidence(lines: list, patterns) -> str:
    for line in lines:
        if _find_signal(line, patterns):
            return line[:160]
    return ""


def _normalize_answers(answers: dict | None) -> dict:
    result = {}
    for key, value in (answers or {}).items():
        if isinstance(value, dict):
            text = (value.get("text") or "").strip()
            skipped = bool(value.get("skipped"))
        else:
            text = str(value or "").strip()
            skipped = False
        if text or skipped:
            result[key] = {"text": text, "skipped": skipped}
    return result


def assess(draft: str, answers: dict | None = None) -> dict:
    lines = _content_lines(draft)
    body = "\n".join(lines)
    answered = _normalize_answers(answers)

    coverage = []
    questions = []

    for dim in DIMENSIONS:
        hits, missing = [], []
        for signal in dim.signals:
            matched = [line for line in lines if _find_signal(line, signal.patterns)]
            strong = [line for line in matched if not _is_vague(line)]
            if strong:
                hits.append(signal)
            else:
                # '담당자에게 문의'처럼 모호한 문장만 있는 경우는 채워진 것으로 치지 않는다.
                missing.append(signal)

        total_weight = sum(s.weight for s in dim.signals) or 1
        hit_weight = sum(s.weight for s in hits)
        draft_ratio = round(hit_weight / total_weight, 2)

        # 답변으로 채워진 신호
        effective_hits = list(hits)
        for signal in missing:
            qid = f"{dim.key}::{signal.key}"
            answer = answered.get(qid)
            if answer and answer["text"]:
                effective_hits.append(signal)

        # 항목 전체를 묻는 질문(base)에 답했다면, 그 항목의 대표 신호 2개가 채워진 것으로 본다.
        # (한 문단으로 답한 내용을 신호 단위로 쪼개 확인할 수 없기 때문)
        base_answer = answered.get(f"{dim.key}::base")
        if base_answer and base_answer["text"]:
            for signal in missing[:2]:
                if signal not in effective_hits:
                    effective_hits.append(signal)
        effective_ratio = round(sum(s.weight for s in effective_hits) / total_weight, 2)

        status = "missing" if not hits else ("covered" if draft_ratio >= 0.6 else "partial")
        coverage.append({
            "key": dim.key,
            "label": dim.label,
            "summary": dim.summary,
            "status": status,
            "draft_ratio": draft_ratio,
            "effective_ratio": effective_ratio,
            "hits": [{"key": s.key, "label": s.label} for s in hits],
            "missing": [{"key": s.key, "label": s.label} for s in missing],
            "guide": dim.guide,
            "misses": list(dim.misses),
            "example": dim.example,
        })

        # 질문 생성: 항목이 통째로 비면 1개, 일부만 차 있으면 빈 신호를 최대 2개까지
        if not hits:
            questions.append({
                "id": f"{dim.key}::base",
                "dimension": dim.key,
                "dimension_label": dim.label,
                "question": dim.base_question,
                "why": dim.why,
                "priority": "high",
                "evidence": "",
                "hint": dim.example,
                "source": "rule",
            })
        else:
            for signal in missing[:2]:
                questions.append({
                    "id": f"{dim.key}::{signal.key}",
                    "dimension": dim.key,
                    "dimension_label": dim.label,
                    "question": dim.signal_questions.get(signal.key, dim.base_question),
                    "why": dim.why,
                    "priority": "high" if draft_ratio < 0.5 else "normal",
                    "evidence": _signal_evidence(lines, signal.patterns) or "",
                    "hint": dim.example,
                    "source": "rule",
                    "signal": signal.label,
                })

    # 모호 표현 되묻기
    vague = []
    for idx, (pattern, reason) in enumerate(VAGUE_PATTERNS):
        for occ, match in enumerate(re.finditer(pattern, body, re.IGNORECASE)):
            if occ >= 2:
                break
            sentence = _sentence_around(body, match.start())
            if not sentence:
                continue
            if _vague_is_answered(pattern, match.group(0), body, match.start()):
                continue
            dim_key = VAGUE_DIMENSIONS.get(pattern) or _guess_dimension(sentence)
            vague.append({
                "id": f"vague::{idx}::{occ}",
                "dimension": dim_key,
                "dimension_label": DIMENSION_MAP[dim_key].label,
                "question": _vague_question(match.group(0), sentence),
                "why": f"'{match.group(0)}'라고만 적혀 있어 후임자가 판단할 수 없습니다({reason}).",
                "priority": "high" if "문의" in match.group(0) or "참고" in match.group(0) else "normal",
                "evidence": sentence[:160],
                "hint": "",
                "source": "vague",
                "signal": "모호 표현",
            })
    # 같은 항목에 모호 표현 질문이 여러 개 붙지 않도록 항목별 1개만 남긴다.
    seen_dims, picked = set(), []
    for item in vague:
        if item["dimension"] in seen_dims:
            continue
        seen_dims.add(item["dimension"])
        picked.append(item)
    questions.extend(picked[:4])

    # 정렬: 우선순위 → 항목 순서
    order = {d.key: i for i, d in enumerate(DIMENSIONS)}
    # 문장 단위 되묻기(모호 표현)는 빈틈 질문 16개 자리와 별도로 최대 4개까지 더한다.
    # 인계자가 쓴 그 문장을 그대로 짚는 질문이라, 빈틈 질문에 밀려 사라지면 안 된다.
    vague_only = [q for q in questions if q["source"] == "vague"][:MAX_VAGUE_QUESTIONS]
    others = [q for q in questions if q["source"] != "vague"][:MAX_RULE_QUESTIONS]
    questions = others + vague_only
    questions.sort(key=lambda q: (0 if q["priority"] == "high" else 1, order.get(q["dimension"], 99)))

    for question in questions:
        answer = answered.get(question["id"])
        question["answer"] = answer["text"] if answer else ""
        question["skipped"] = bool(answer and answer["skipped"])
        question["status"] = ("answered" if answer and answer["text"]
                              else "skipped" if question["skipped"] else "unanswered")

    # '핵심 질문'은 화면의 '핵심 질문만' 필터가 쓰는 묶음이다.
    # 항목이 통째로 비었거나 우선순위가 높은 질문(priority='high')을 센다.
    core = [q for q in questions if q.get("priority") == "high"]
    stats = {
        "total": len(questions),
        "answered": sum(1 for q in questions if q["status"] == "answered"),
        "skipped": sum(1 for q in questions if q["status"] == "skipped"),
        "unanswered": sum(1 for q in questions if q["status"] == "unanswered"),
        "core_total": len(core),
        "core_answered": sum(1 for q in core if q["status"] == "answered"),
        "core_unanswered": sum(1 for q in core if q["status"] == "unanswered"),
    }

    draft_score = round(sum(c["draft_ratio"] for c in coverage) / len(coverage), 2)
    effective_score = round(sum(c["effective_ratio"] for c in coverage) / len(coverage), 2)

    return {
        "coverage": coverage,
        "questions": questions,
        "vague": vague,
        "stats": stats,
        "summary": {
            "dimensions": len(coverage),
            "covered": sum(1 for c in coverage if c["status"] == "covered"),
            "partial": sum(1 for c in coverage if c["status"] == "partial"),
            "missing": sum(1 for c in coverage if c["status"] == "missing"),
            "draft_score": draft_score,
            "effective_score": effective_score,
        },
    }


def _is_vague(line: str) -> bool:
    """이 줄이 '알맹이 없는' 줄인가.

    모호 표현이 걸려도 같은 자리에 기준·양식·명단이 적혀 있으면(가드) 알맹이가 있는 줄로 본다.
    예) '특이사항이 발생하면(금액 변동 10% 이상) 정해진 보고서 양식으로 보고합니다'
        → 되묻지도 않고, '보고서 양식·제출' 신호도 채운 것으로 센다.
    """
    for pattern, _reason in VAGUE_PATTERNS:
        match = re.search(pattern, line, re.IGNORECASE)
        if match and not _vague_is_answered(pattern, match.group(0), line, match.start()):
            return True
    return False


def _context_around(text: str, index: int) -> str:
    """매치가 있는 줄과 앞뒤 줄 — '인접 문맥'까지 보고 판단할 때 쓴다."""
    lines = text.split("\n")
    offset = 0
    for i, line in enumerate(lines):
        if offset <= index <= offset + len(line):
            return "\n".join(lines[max(0, i - 1): i + 2])
        offset += len(line) + 1
    return text[index:index + 200]


def _vague_is_answered(pattern: str, phrase: str, text: str, index: int) -> bool:
    """같은 문장·인접 문맥에 이미 기준(%, 원, 일, 건)이나 양식명이 적혀 있으면 묻지 않는다.

    예) "특이사항(금액 변동 10% 이상) 발생 시 정해진 보고서 양식으로 보고" → 질문 없음
        "특이사항 발생 시 보고" → 기준·양식·경로를 묻는 질문
    """
    guard = VAGUE_GUARDS.get(pattern) or {}
    context = phrase + "\n" + _context_around(text, index)
    if any(re.search(rule, context, re.IGNORECASE) for rule in guard.get("skip_if_any", ())):
        return True
    needed = guard.get("skip_if_all", ())
    return bool(needed) and all(re.search(rule, context, re.IGNORECASE) for rule in needed)


def _sentence_around(text: str, index: int) -> str:
    start = max(text.rfind("\n", 0, index) + 1, 0)
    end = text.find("\n", index)
    if end == -1:
        end = len(text)
    return text[start:end].strip()[:200]


#: 모호한 문장을 어느 항목으로 되물을지 정할 때 쓰는 힌트
GUESS_HINTS = (
    (r"진행|현안|미결|계류", "pending"),
    (r"폴더|드라이브|경로|최신|버전", "documents"),
    (r"권한|시스템|계정|비밀번호", "systems"),
    (r"예산|계약|정산|지급", "budget"),
    (r"연락처|전화|메일|문의", "contacts"),
    (r"규정|약관|조항|법령", "rules"),
)


def _guess_dimension(sentence: str) -> str:
    best, best_score = "exception", 0
    for dim in DIMENSIONS:
        score = sum(1 for signal in dim.signals if _find_signal(sentence, signal.patterns))
        if score > best_score:
            best, best_score = dim.key, score
    for pattern, key in GUESS_HINTS:
        if re.search(pattern, sentence) and DIMENSION_MAP.get(key):
            return key
    return best


def _vague_question(phrase: str, sentence: str) -> str:
    short = sentence if len(sentence) <= 60 else sentence[:57] + "…"
    if "특이" in phrase or "이상" in phrase:
        return (f"“{short}” — 어떤 상황을 특이사항·이상으로 보는지 기준을 숫자로 알려 주세요"
                "(예: 일정이 며칠 이상 지연될 때, 금액이 몇 %·몇 원 변동될 때, 특정 유형의 민원이 들어올 때). "
                "그때 어떤 보고 양식(서식)을 써서 어느 경로(메신저·메일·전화)로, 누구에게 보고하는지도요.")
    if "관련자" in phrase or "관계자" in phrase or "배포" in phrase:
        return (f"“{short}” — 공유 대상이 누구인지 알려 주세요. 수신·참조(CC) 명단이나 사내 배포 그룹명, "
                "원본 파일 그대로 보내는지 PDF 등으로 변환해서 보내는지, "
                "제목·본문에 늘 쓰는 고정 양식이 있는지도요.")
    if "문의" in phrase or "참고" in phrase:
        return f"“{short}”라고 적혀 있는데, 그 정보를 문서 안에 옮겨 적을 수 있을까요? 후임자가 바로 쓸 수 있어야 합니다."
    if any(word in phrase for word in ("유선", "전화", "구두")):
        return (f"“{short}” — 누구에게 어떤 번호로 확인하는 것인지, 확인한 결과를 어디에 남기는지 알려 주세요. "
                "담당자가 부재할 때는 누가 대신 확인하는지도요.")
    if any(word in phrase for word in ("정기", "주기", "수시", "매번", "때때로", "때마다")):
        return (f"“{short}” — '{phrase}'가 정확히 언제인지 알려 주세요. 매주라면 무슨 요일, 매월이라면 며칠, "
                "분기라면 몇 월인지요. 그날이 주말·공휴일이면 언제까지 하는지도요.")
    if "관행" in phrase or "관례" in phrase:
        return (f"“{short}” — 그 관행이 언제부터인지, 지금도 그렇게 하는지, 문서로 남은 근거(규정·예규·사내 공지)가 "
                "있는지 알려 주세요. 근거가 없으면 제가 잘못해도 판단 기준을 댈 수가 없습니다.")
    if "별도" in phrase or "따로" in phrase:
        return (f"“{short}” — '별도'가 무엇을, 어느 시스템·메일에, 어떤 양식으로 하는 것인지 알려 주세요. "
                "결재를 거치는지, 마감이 정해져 있는지도요.")
    if "상황" in phrase or "경우" in phrase or "따라" in phrase:
        return f"“{short}”에서 '상황'이 구체적으로 무엇을 말하는지, 어떤 조건일 때 그렇게 하는지 알려 주세요."
    if "추후" in phrase or "미정" in phrase or "확인" in phrase:
        return f"“{short}” — 아직 정해지지 않은 부분은 언제, 누가 정하는지와 그때까지 어떻게 처리하는지 알려 주세요."
    if "대부분" in phrase or "보통" in phrase:
        return f"“{short}”에서 '예외'에 해당하는 경우는 어떤 경우인지 알려 주세요."
    if "규정" in phrase or "지침" in phrase:
        return (f"“{short}” — 어느 규정의 몇 조인지, 규정에 없는 예외는 무엇을 기준으로 하는지 알려 주세요. "
                "개정되면 어디서 확인하는지도요.")
    if "재량" in phrase or "편한" in phrase:
        return f"“{short}” — 제가 어디까지 정해서 처리해도 되는지, 넘기 전에 누구에게 말해야 하는지 알려 주세요."
    return f"“{short}” 부분을 조금 더 구체적으로 알려 주세요. 후임자가 같은 판단을 할 수 있을 만큼요."


def analyze(draft: str, answers: dict | None = None, llm: LLMClient | None = None,
            masked_text: str | None = None, images: list | None = None) -> dict:
    """규칙 기반 결과 + (가능하면) LLM이 더한 질문을 합쳐 돌려준다.

    `masked_text`는 LLM에 보낼 사본(외부 모드에서는 서버가 가린 사본을 강제로 넘긴다).
    `images`는 그림을 읽는 모드에서만 서버가 넘기는 [{name, mime, data(bytes)}] 목록이다.
    """
    result = assess(draft, answers)
    llm_client = llm or LLMClient()
    llm_note, added = None, []

    if not llm_client.is_demo and llm_client.available:
        existing = [{"question": q["question"]} for q in result["questions"]]
        covered = [c["label"] for c in result["coverage"] if c["status"] == "covered"]
        added, llm_note = llm_client.extra_questions(masked_text or draft, covered, existing,
                                                     images=images)
        seen = {q["question"].strip() for q in result["questions"]}
        for item in added:
            if item["question"] in seen:
                continue
            dim_key = item["dimension"] if item["dimension"] in DIMENSION_MAP else _guess_dimension(item["question"])
            result["questions"].append({
                "id": f"llm::{len(result['questions'])}",
                "dimension": dim_key,
                "dimension_label": DIMENSION_MAP[dim_key].label,
                "question": item["question"],
                "why": item["why"],
                "priority": "normal",
                "evidence": item["evidence"],
                "hint": "",
                "source": "llm",
                "answer": "",
                "skipped": False,
                "status": "unanswered",
            })
            seen.add(item["question"])

    result["llm"] = {
        **llm_client.describe(),
        "added": len(added),
        "note": llm_note,
    }
    return result


def unanswered(result: dict) -> list:
    return [q for q in result.get("questions", []) if q.get("status") == "unanswered"]
