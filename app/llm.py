"""LLM 어댑터.

세 가지 모드를 같은 인터페이스로 쓴다.
- demo   : 외부 호출 없이 규칙 기반으로만 동작 (API 키 없이 바로 시연 가능)
- openai : OpenAI 호환 /chat/completions 엔드포인트 (OpenAI, Azure 게이트웨이, vLLM 등)
- ollama : 로컬 Ollama /api/chat (사내망·온프레미스 시연용)

설계 원칙
- 이 앱의 핵심 판단(빈틈 탐지, 약관 조항 매칭)은 LLM 없이도 동작해야 한다.
  LLM은 '질문을 더 자연스럽게 늘리는' 보조로만 쓰고, 실패하면 조용히 규칙 결과만 낸다.
- 외부로 나가는 본문은 항상 마스킹된 사본이다(호출부에서 보장).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 30


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def config_from_env() -> dict:
    provider = (_env("LLM_PROVIDER", "demo") or "demo").lower()
    if provider in ("", "none", "offline"):
        provider = "demo"
    if provider in ("openai_compatible", "openai-compatible", "api"):
        provider = "openai"
    return {
        "provider": provider,
        "base_url": _env("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        "model": _env("LLM_MODEL", "gpt-4o-mini"),
        "api_key": _env("LLM_API_KEY", ""),
        "timeout": int(_env("LLM_TIMEOUT", str(DEFAULT_TIMEOUT)) or DEFAULT_TIMEOUT),
    }


class LLMClient:
    def __init__(self, config: dict | None = None):
        self.config = config or config_from_env()

    # -- 상태 -------------------------------------------------------------
    @property
    def provider(self) -> str:
        return self.config.get("provider", "demo")

    @property
    def is_demo(self) -> bool:
        return self.provider == "demo"

    @property
    def available(self) -> bool:
        if self.is_demo:
            return False
        if self.provider == "openai":
            # 사내 AI 게이트웨이가 키 없이 열려 있는 경우가 있어 base_url로도 판단한다.
            if self.config.get("allow_no_key") and self.config.get("base_url"):
                return True
            return bool(self.config.get("api_key"))
        return True  # ollama: 로컬 서버가 떠 있는지는 호출해 봐야 안다

    def describe(self) -> dict:
        if self.is_demo:
            return {"provider": "demo", "label": "데모(오프라인) 모드",
                    "detail": "외부 전송 없음 · 규칙 기반 질문 생성",
                    "available": True}
        label = "OpenAI 호환 API" if self.provider == "openai" else "Ollama(로컬)"
        detail = f"{self.config.get('model')} @ {self.config.get('base_url')}"
        return {"provider": self.provider, "label": label, "detail": detail,
                "available": self.available}

    # -- 호출 -------------------------------------------------------------
    def _chat(self, system: str, user: str) -> str:
        if self.provider == "openai":
            url = f"{self.config['base_url']}/chat/completions"
            body = {
                "model": self.config["model"],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.get('api_key', '')}",
            }
        elif self.provider == "ollama":
            url = f"{self.config['base_url']}/api/chat"
            body = {
                "model": self.config["model"],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.2},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            headers = {"Content-Type": "application/json"}
        else:
            raise RuntimeError("데모 모드에서는 LLM을 호출하지 않습니다.")

        request = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=self.config.get("timeout", DEFAULT_TIMEOUT)) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        if self.provider == "openai":
            return payload["choices"][0]["message"]["content"]
        return payload["message"]["content"]

    def extra_questions(self, masked_draft: str, covered: list, existing: list) -> tuple:
        """후임자 관점 질문을 더 만들어 (질문목록, 경고)로 돌려준다."""
        if not self.available:
            return [], None

        system = (
            "너는 인수인계서를 처음 받아 든 후임자다. 초안을 읽고 **첫 주에 실제로 손이 멈추는 지점**을 "
            "구체적으로 되묻는 꼬리질문을 만든다. 지켜야 할 것: "
            "① '항목이 부족하다'는 지적이 아니라, 초안의 문장을 직접 인용하고 그 상황을 묻는다. "
            "② 화면·시스템을 쓰는 일이면 '어느 메뉴에서 어떤 버튼을 누르는지'(예: 승인 신청은 어느 화면의 어떤 메뉴로 들어가나요?)를 묻는다. "
            "③ 승인·보고가 나오면 결재가 어디까지 가는지(팀장 전결로 끝나는지, 부장님·본부장 의견까지 확인해야 하는지)를 묻는다. "
            "④ 날짜·마감이 나오면 주말·공휴일이면 언제까지로 보는지, 지연되면 누구에게 보고하는지를 묻는다. "
            "⑤ 사람이 나오면 그 사람이 부재·퇴사할 때의 대결자나 비상 연락 루트를 묻는다. "
            "⑥ 폴더·자료가 나오면 정확한 경로와 최신본을 어떻게 구분하는지를 묻는다. "
            "⑦ '관행상·적절히·유선 확인·별도 보고·대부분' 같은 표현은 그 문장을 인용해 실제 기준(금액·기간·건수)을 캐묻는다. "
            "⑧ '특이사항 발생 시·이상이 있을 경우'가 나오면 무엇을 특이사항으로 보는지(일정·금액·건수 기준)와 "
            "그때 어떤 보고 양식(서식)을 써서 어느 경로로 누구에게 보고하는지를 묻는다. "
            "같은 문장에 이미 기준(%, 원, 일, 건)이나 양식명(보고서·서식·양식)이 적혀 있으면 묻지 않는다. "
            "⑨ 진행 중인 건이 나오면 **공이 누구에게 넘어가 있는지**(상대 회신을 기다리는 건과 후임자가 먼저 연락할 건)와 "
            "마지막으로 주고받은 메일·공문 제목을 묻는다. "
            "⑩ 보고서 숫자·데이터가 나오면 어느 시스템에서 어떤 조건으로 뽑는지, 뽑은 뒤 수동으로 제외하거나 보정하는 예외 항목이 있는지 묻는다. "
            "⑪ '관련자 공유·배포'가 나오면 수신·참조(CC) 명단과 사내 메일링 그룹, 원본 전송인지 PDF 변환인지, 고정 제목 양식을 묻는다. "
            "⑫ 결재자·팀장 이야기가 나오면 그분이 유독 꼼꼼히 보는 포인트(전년 대비 증감, 결론 요약, 구두 사전 공유)를 묻는다. "
            "원칙: 이미 초안에 적혀 있는 내용(기준·양식·명단·경로)은 다시 묻지 않고, 빈 구멍과 모호한 문장만 묻는다. "
            "나쁜 예: '예외 상황을 구체적으로 작성해 주세요', '연락처를 보완해 주세요'(항목 나열일 뿐이다). "
            "좋은 예: '본문에 \"대부분 규정대로 처리\"라고 적혀 있는데, 실제로 반려되는 건은 어떤 경우인가요? 그 기준이 금액인지 서류인지 알려 주세요.' "
            "이미 만들어진 질문과 겹치지 않게 하고, 반드시 JSON만 출력한다: "
            "{\"questions\": [{\"dimension\": \"항목키\", \"question\": \"질문\", \"why\": \"왜 필요한지 한 문장\", \"evidence\": \"초안 인용\"}]}. "
            "질문은 최대 5개, 한국어 존댓말, 각 질문은 한두 문장."
        )
        user = json.dumps(
            {
                "항목키": ["scope", "routine", "exception", "contacts", "systems", "rules",
                         "pending", "documents", "budget", "reporting", "verify", "support"],
                "이미_다룬_항목": covered,
                "이미_만든_질문": [q["question"] for q in existing],
                "초안": masked_draft[:6000],
            },
            ensure_ascii=False,
        )
        try:
            raw = self._chat(system, user)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, KeyError, ValueError) as exc:
            return [], f"LLM 호출에 실패해 규칙 기반 질문만 표시합니다 ({type(exc).__name__}: {exc})"

        questions = []
        try:
            data = json.loads(raw)
            for item in (data.get("questions") or [])[:5]:
                text = str(item.get("question", "")).strip()
                if not text:
                    continue
                questions.append({
                    "dimension": str(item.get("dimension", "")).strip() or "exception",
                    "question": text,
                    "why": str(item.get("why", "")).strip() or "후임자가 같은 지점에서 막힐 수 있습니다.",
                    "evidence": str(item.get("evidence", "")).strip(),
                    "source": "llm",
                })
        except (json.JSONDecodeError, AttributeError, TypeError):
            return [], "LLM 응답을 해석하지 못해 규칙 기반 질문만 표시합니다."
        return questions, None
