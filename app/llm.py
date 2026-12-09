"""LLM 어댑터.

세 가지 모드를 같은 인터페이스로 쓴다.
- demo   : 외부 호출 없이 규칙 기반으로만 동작 (API 키 없이 바로 시연 가능)
- openai : OpenAI 호환 /chat/completions 엔드포인트 (OpenAI, Azure 게이트웨이, vLLM 등)
- ollama : 로컬 Ollama /api/chat (사내망·온프레미스 시연용)

설계 원칙
- 이 앱의 핵심 판단(빈틈 탐지, 약관 조항 매칭)은 LLM 없이도 동작해야 한다.
  LLM은 '질문을 더 자연스럽게 늘리는' 보조로만 쓰고, 실패하면 조용히 규칙 결과만 낸다.
- 외부 AI로 나가는 본문은 **서버가 마스킹을 강제한다**. 호출부(`app/server.py`)가
  가린 사본을 넘기고, 이 모듈도 `config["mask_required"]`(= 외부 모드)이면 전송 직전에
  한 번 더 가린다(이중 확인). 화면 토글로는 끌 수 없다.
- 사내 게이트웨이가 요구하는 커스텀 헤더는 환경변수 JSON으로 받는다
  (`INTERNAL_AI_HEADERS`, `LLM_HEADERS` — `parse_headers()`).
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 30

#: 그림 1장의 상한(base64 인코딩 전 바이트). 이보다 크면 조용히 건너뛰고 안내만 남긴다.
MAX_IMAGE_BYTES = 1_500_000
#: 한 번에 보내는 그림 개수 상한.
MAX_IMAGES = 4
#: OpenAI 호환 `image_url` 이 받는 형식만 보낸다(그 외 bmp·tiff·svg·emf는 텍스트만).
IMAGE_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _warn(message: str) -> None:
    """설정 오류는 앱을 죽이지 않고 경고만 남긴다(폐쇄망에서 오타 하나로 멈추면 곤란)."""
    sys.stderr.write(f"[설정 경고] {message}\n")


def parse_headers(raw: str, source: str = "LLM_HEADERS") -> dict:
    """`{"X-Dept-Code":"1234"}` 같은 JSON 문자열을 요청 헤더 dict로 바꾼다.

    잘못된 JSON·dict가 아닌 값·문자열로 바꿀 수 없는 값은 조용히 건너뛰고 경고만 남긴다.
    (사내 게이트웨이가 요구하는 X- 계열 헤더를 코드 수정 없이 넣기 위한 통로)
    """
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        _warn(f"{source} 값이 JSON이 아닙니다. 무시했습니다. 예: "
              '{"X-Dept-Code":"1234","X-Trace":"pickle"}')
        return {}
    if not isinstance(data, dict):
        _warn(f"{source} 값은 JSON 객체({{...}})여야 합니다. 무시했습니다.")
        return {}

    headers = {}
    for key, value in data.items():
        name = str(key).strip()
        if not name:
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        if not isinstance(value, (str, int, float)):
            _warn(f"{source}의 '{name}' 값이 문자열로 바꿀 수 없어 건너뛰었습니다.")
            continue
        headers[name] = str(value)
    return headers


def config_from_env() -> dict:
    provider = (_env("LLM_PROVIDER", "demo") or "demo").lower()
    if provider in ("", "none", "offline"):
        provider = "demo"
    if provider in ("openai_compatible", "openai-compatible", "api"):
        provider = "openai"
    return {
        "provider": provider,
        # 외부 AI 주소는 기본값으로 두지 않는다. 명시(LLM_BASE_URL)가 없으면 주소 없음 =
        # 호출하지 않음. 저장소 코드에 외부 AI 도메인이 남지 않게 하려는 보안 감사 조치.
        "base_url": _env("LLM_BASE_URL").rstrip("/"),
        "model": _env("LLM_MODEL", "gpt-4o-mini"),
        "api_key": _env("LLM_API_KEY", ""),
        "timeout": int(_env("LLM_TIMEOUT", str(DEFAULT_TIMEOUT)) or DEFAULT_TIMEOUT),
        "headers": parse_headers(_env("LLM_HEADERS"), "LLM_HEADERS"),
        # 외부 AI 모드는 마스킹을 끌 수 없다(서버가 이 값을 보고 전송 직전에 가린다).
        "mask_required": provider != "demo",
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
        if not self.config.get("base_url"):
            return False
        if self.provider == "openai":
            # 사내 AI 게이트웨이가 키 없이 열려 있는 경우가 있어 base_url로도 판단한다.
            if self.config.get("allow_no_key"):
                return True
            return bool(self.config.get("api_key"))
        return True  # ollama: 로컬 서버가 떠 있는지는 호출해 봐야 안다

    def describe(self) -> dict:
        if self.is_demo:
            return {"provider": "demo", "label": "데모(오프라인) 모드",
                    "detail": "외부 전송 없음 · 규칙 기반 질문 생성",
                    "available": True}
        label = "OpenAI 호환 API" if self.provider == "openai" else "Ollama(로컬)"
        if not self.config.get("base_url"):
            detail = "주소가 설정되지 않았습니다(LLM_BASE_URL 또는 INTERNAL_AI_BASE_URL)."
        else:
            detail = f"{self.config.get('model')} @ {self.config.get('base_url')}"
        return {"provider": self.provider, "label": label, "detail": detail,
                "available": self.available, "mask_required": bool(self.config.get("mask_required")),
                "header_names": sorted(self.config.get("headers") or {})}

    # -- 호출 -------------------------------------------------------------
    def _request_headers(self, base: dict) -> dict:
        """기본 헤더 + 환경변수 커스텀 헤더(`X-` 계열 등)."""
        headers = dict(base)
        for name, value in (self.config.get("headers") or {}).items():
            headers[str(name)] = str(value)
        return headers

    def _outgoing_user_text(self, user: str) -> str:
        """외부 모드이면 전송 직전에 한 번 더 가린다(호출부가 놓쳐도 원문이 나가지 않게)."""
        if not self.config.get("mask_required"):
            return user
        from . import masking  # 순환 임포트 방지: 전송 시점에만 가져온다

        return masking.mask_text(user).text

    @staticmethod
    def _image_parts(images) -> list:
        """(name, mime, bytes) 목록을 OpenAI 호환 `image_url` part로 바꾼다."""
        parts = []
        for image in list(images or [])[:MAX_IMAGES]:
            data = image.get("data") if isinstance(image, dict) else None
            mime = (image.get("mime") if isinstance(image, dict) else "") or "image/png"
            if not data:
                continue
            if len(data) > MAX_IMAGE_BYTES:
                continue
            if mime not in IMAGE_MIME.values():
                continue
            encoded = base64.b64encode(data).decode("ascii")
            parts.append({"type": "image_url",
                          "image_url": {"url": f"data:{mime};base64,{encoded}"}})
        return parts

    def _chat(self, system: str, user: str, images=None) -> str:
        if self.provider == "demo":
            raise RuntimeError("데모 모드에서는 LLM을 호출하지 않습니다.")

        user = self._outgoing_user_text(user)
        image_parts = self._image_parts(images)
        content = user
        if image_parts and self.provider == "openai":
            content = [{"type": "text", "text": user}, *image_parts]

        if self.provider == "openai":
            url = f"{self.config['base_url']}/chat/completions"
            body = {
                "model": self.config["model"],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": content},
                ],
            }
            headers = self._request_headers({
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.get('api_key', '')}",
            })
        else:  # ollama
            url = f"{self.config['base_url']}/api/chat"
            message = {"role": "user", "content": user}
            if image_parts:
                # Ollama 는 같은 메시지의 `images` 배열에 base64 문자열을 담는다.
                message["images"] = [part["image_url"]["url"].split(",", 1)[-1]
                                     for part in image_parts]
            body = {
                "model": self.config["model"],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.2},
                "messages": [
                    {"role": "system", "content": system},
                    message,
                ],
            }
            headers = self._request_headers({"Content-Type": "application/json"})

        request = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=self.config.get("timeout", DEFAULT_TIMEOUT)) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        if self.provider == "openai":
            return payload["choices"][0]["message"]["content"]
        return payload["message"]["content"]

    def extra_questions(self, masked_draft: str, covered: list, existing: list,
                        images=None) -> tuple:
        """후임자 관점 질문을 더 만들어 (질문목록, 경고)로 돌려준다.

        `images`는 [(name, mime, bytes)] 목록이며, 이 모드가 그림을 읽을 때만 호출부가 넘긴다.
        """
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
        if images:
            system += (" 첨부된 그림(조직도·화면 캡처·표)도 함께 본다. 그림에만 있고 글로는 알 수 없는 내용"
                       "(메뉴 경로, 조직·담당, 숫자)을 질문 근거로 쓸 수 있다. 그림 속 글자를 그대로 옮겨 적지는 않는다.")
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
            raw = self._chat(system, user, images=images)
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
