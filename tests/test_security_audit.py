"""2026-12-09 사내 보안 감사 지적 4건의 회귀 테스트.

1. 외부 AI 모드에서 마스킹 토글을 꺼도 원문이 나가지 않는다(서버 강제 + 전송 직전 이중 확인).
2. 사내 게이트웨이 커스텀 헤더(`INTERNAL_AI_HEADERS`·`LLM_HEADERS`)가 실제 요청 헤더에 실린다.
3. `.env` 자동 로드(새 의존성 없음) - 기존 환경변수가 우선한다.
4. 그림을 읽는 모드에서만 `image_url` part가 실제 요청에 들어간다(외부 모드는 글자만, 실패 시 폴백).

스텁 서버는 127.0.0.1의 임의 포트에 띄우고, 실제 `urllib.request`가 만든 헤더·바디를 그대로 잡는다.
"""

from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
import threading
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app import ai_modes
from app.env_loader import load_env, parse_env_text
from app.llm import LLMClient, config_from_env, parse_headers
from app.server import IMAGE_STORE, create_app

ROOT = Path(__file__).resolve().parent.parent

DRAFT = (
    "# 인수인계서 — 계약 업무\n"
    "- 담당 업무: 이용계약 변경 접수와 요금 이의신청 1차 회신\n"
    "- 연락처: 고객센터 010-1234-5678, 담당자 메일 hangyeol@example.com\n"
    "- 주민등록번호 예시 900101-1234567\n"
)


# ---------------------------------------------------------------------------
# 스텁 AI 서버 (OpenAI 호환 /models · /chat/completions)
# ---------------------------------------------------------------------------

class _CaptureHandler(BaseHTTPRequestHandler):
    requests: list = []          # [{"method","path","headers","body"}]

    def _record(self, method: str, body: bytes) -> None:
        headers = {key: value for key, value in self.headers.items()}
        _CaptureHandler.requests.append({
            "method": method, "path": self.path, "headers": headers, "body": body,
        })

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 규약
        self._record("GET", b"")
        payload = b'{"data": []}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._record("POST", body)
        content = json.dumps({"questions": []}, ensure_ascii=False)
        payload = json.dumps({"choices": [{"message": {"content": content}}]},
                             ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def stub_ai():
    _CaptureHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def clean_state():
    ai_modes.RUNTIME_ENDPOINTS.clear()
    IMAGE_STORE.clear()
    for name in ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_HEADERS",
                 "INTERNAL_AI_BASE_URL", "INTERNAL_AI_HEADERS", "INTERNAL_AI_MODEL"):
        os.environ.pop(name, None)
    yield
    ai_modes.RUNTIME_ENDPOINTS.clear()
    IMAGE_STORE.clear()


@pytest.fixture
def client():
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as test_client:
        yield test_client


def _posts() -> list:
    return [item for item in _CaptureHandler.requests if item["method"] == "POST"]


def _last_body_text() -> str:
    posts = _posts()
    assert posts, "LLM 호출이 일어나지 않았습니다"
    return posts[-1]["body"].decode("utf-8")


def _last_user_text() -> str:
    """마지막 요청에서 user 메시지의 글자 부분(JSON 이스케이프를 푼 실제 문장)."""
    body = json.loads(_last_body_text())
    content = body["messages"][1]["content"]
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
    return content


# ---------------------------------------------------------------------------
# 지적 1 — 외부 모드는 마스킹을 끌 수 없다
# ---------------------------------------------------------------------------

def test_external_mode_ignores_mask_toggle_and_sends_masked_text(client, stub_ai, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", stub_ai)
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    data = client.post("/api/analyze", json={
        "text": DRAFT, "answers": {}, "mask": False, "ai_mode": "external_masked",
    }).get_json()

    assert data["masking"]["enabled"] is True
    assert data["masking"]["forced"] is True
    assert "가린 사본" in data["masking"]["notice"]
    # 실제로 나간 본문에 원본 전화번호·주민번호·이메일이 없고 자리표시자가 있다.
    body = _last_body_text()
    assert "010-1234-5678" not in body
    assert "900101-1234567" not in body
    assert "hangyeol@example.com" not in body
    assert "[휴대전화]" in _last_user_text()


def test_llm_client_masks_even_when_caller_passes_raw_text(client, stub_ai, monkeypatch):
    """호출부가 실수로 원문을 넘겨도 전송 직전(config.mask_required)에 한 번 더 가린다."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", stub_ai)
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    from app import gap

    config = ai_modes.config_for("external_masked")
    assert config["mask_required"] is True
    gap.analyze(DRAFT, answers={}, llm=LLMClient(config), masked_text=DRAFT)

    body = _last_body_text()
    assert "010-1234-5678" not in body
    assert "[휴대전화]" in _last_user_text()


def test_internal_mode_still_respects_mask_toggle(client, stub_ai, monkeypatch):
    """사내망 안에서는 기존처럼 화면 토글을 존중한다(원문 전송 허용)."""
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", stub_ai)

    data = client.post("/api/analyze", json={
        "text": DRAFT, "answers": {}, "mask": False, "ai_mode": "internal_text",
    }).get_json()

    assert data["masking"]["enabled"] is False
    assert data["masking"]["forced"] is False
    assert "010-1234-5678" in _last_user_text()


def test_mask_preview_matches_what_would_be_sent(client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    preview = client.post("/api/mask", json={
        "text": DRAFT, "mask": False, "ai_mode": "external_masked",
    }).get_json()
    assert preview["enabled"] is True
    assert preview["forced"] is True
    assert "010-1234-5678" not in preview["preview"]
    assert "[휴대전화]" in preview["preview"]


# ---------------------------------------------------------------------------
# 지적 2 — 커스텀 헤더
# ---------------------------------------------------------------------------

def test_internal_custom_headers_reach_chat_request(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    monkeypatch.setenv("INTERNAL_AI_HEADERS", '{"X-Dept-Code":"1234","X-Trace":"pickle-01"}')

    client.post("/api/analyze", json={"text": DRAFT, "answers": {}, "ai_mode": "internal_text"})

    headers = _posts()[-1]["headers"]
    assert headers.get("X-Dept-Code") == "1234"
    assert headers.get("X-Trace") == "pickle-01"
    assert headers.get("Content-Type") == "application/json"


def test_internal_custom_headers_reach_connection_probe(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    monkeypatch.setenv("INTERNAL_AI_HEADERS", '{"X-Dept-Code":"1234"}')

    data = client.post("/api/ai/check", json={"mode": "internal_text"}).get_json()
    assert data["ok"] is True
    gets = [item for item in _CaptureHandler.requests if item["method"] == "GET"]
    assert gets and gets[-1]["headers"].get("X-Dept-Code") == "1234"


def test_external_custom_headers_reach_request(client, stub_ai, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", stub_ai)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_HEADERS", '{"X-Org-Key":"org-9"}')

    client.post("/api/analyze", json={"text": DRAFT, "answers": {}, "ai_mode": "external_masked"})
    assert _posts()[-1]["headers"].get("X-Org-Key") == "org-9"


def test_broken_header_json_is_ignored_not_fatal(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    monkeypatch.setenv("INTERNAL_AI_HEADERS", '{"X-Dept-Code": ')   # 깨진 JSON

    data = client.post("/api/analyze", json={"text": DRAFT, "answers": {}, "ai_mode": "internal_text"})
    assert data.status_code == 200
    headers = _posts()[-1]["headers"]
    assert not any(name.lower().startswith("x-dept") for name in headers)


def test_parse_headers_only_keeps_stringifiable_values():
    assert parse_headers('{"X-A":"1","X-B":2,"X-C":true,"X-D":{"n":1}}',
                         "TEST_HEADERS") == {"X-A": "1", "X-B": "2", "X-C": "true"}
    assert parse_headers("", "TEST_HEADERS") == {}
    assert parse_headers('["X-A"]', "TEST_HEADERS") == {}


def test_describe_lists_header_names_only(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    monkeypatch.setenv("INTERNAL_AI_HEADERS", '{"X-Dept-Code":"secret-value"}')

    data = client.post("/api/analyze", json={"text": DRAFT, "ai_mode": "internal_text"}).get_json()
    assert data["ai"]["header_names"] == ["X-Dept-Code"]
    assert "secret-value" not in json.dumps(data, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 지적 2(추가) — 외부 AI 기본 주소 제거 · 기본 모드 offline_rules
# ---------------------------------------------------------------------------

def test_no_default_external_address(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    config = config_from_env()
    assert config["base_url"] == ""
    client = LLMClient(config)
    assert client.available is False
    assert "주소가 설정되지 않았습니다" in client.describe()["detail"]


def test_default_mode_is_offline_even_with_external_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9")
    assert ai_modes.default_key() == "offline_rules"

    monkeypatch.setenv("INTERNAL_AI_BASE_URL", "http://127.0.0.1:9")
    assert ai_modes.default_key() == "internal_text"


def test_external_mode_without_address_reports_not_configured(client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    data = client.post("/api/ai/check", json={"mode": "external_masked"}).get_json()
    assert data["ok"] is False
    assert data["status"] == "not_configured"
    assert "주소" in data["reason"]


# ---------------------------------------------------------------------------
# 지적 3 — .env 자동 로드
# ---------------------------------------------------------------------------

def test_parse_env_text_handles_comments_quotes_and_export():
    text = (
        "# 주석\n"
        "\n"
        "LLM_PROVIDER=demo\n"
        'LLM_MODEL="gpt-4o-mini"\n'
        "INTERNAL_AI_API_KEY='a b c'\n"
        "export HOST=0.0.0.0\n"
        "LLM_TIMEOUT=45   # 초\n"
    )
    values = parse_env_text(text)
    assert values["LLM_PROVIDER"] == "demo"
    assert values["LLM_MODEL"] == "gpt-4o-mini"
    assert values["INTERNAL_AI_API_KEY"] == "a b c"
    assert values["HOST"] == "0.0.0.0"
    assert values["LLM_TIMEOUT"] == "45"


def test_load_env_does_not_override_existing_variables(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("SEC_TEST_KEY=from-file\nSEC_TEST_ONLY=only-file\n", encoding="utf-8")
    monkeypatch.setenv("SEC_TEST_KEY", "from-env")
    monkeypatch.delenv("SEC_TEST_ONLY", raising=False)

    summary = load_env(env_file)
    assert os.environ["SEC_TEST_KEY"] == "from-env"        # 기존 값 우선
    assert os.environ["SEC_TEST_ONLY"] == "only-file"      # 없는 값만 채움
    assert summary["applied"] == 1


def test_run_py_loads_dotenv_before_app(tmp_path):
    (tmp_path / ".env").write_text("SEC_RUN_FLAG=loaded-by-run\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("SEC_RUN_FLAG", None)
    code = "import os, run; print(os.environ.get('SEC_RUN_FLAG'))"
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "loaded-by-run"


# ---------------------------------------------------------------------------
# 지적 4 — 그림 실제 전송
# ---------------------------------------------------------------------------

def _png(rgb: tuple) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw = b"\x00" + bytes(rgb)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _docx_with_images(count: int = 2, extra: dict | None = None) -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph("이용계약 변경 인수인계 초안")
    document.add_paragraph("- 담당 업무: 계약 변경 접수, 요금 이의신청 1차 회신")
    for index in range(count):
        document.add_picture(io.BytesIO(_png((20 * index, 120, 200))))
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()
    if extra:
        patched = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as original, \
                zipfile.ZipFile(patched, "w", zipfile.ZIP_DEFLATED) as copy:
            for item in original.infolist():
                copy.writestr(item, original.read(item.filename))
            for name, payload in extra.items():
                copy.writestr(name, payload)
        data = patched.getvalue()
    return data


def _upload(client, data: bytes, filename: str = "handover_with_image.docx") -> dict:
    response = client.post("/api/parse", data={"file": (io.BytesIO(data), filename)},
                           content_type="multipart/form-data")
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_parse_returns_image_token_and_names(client):
    payload = _upload(client, _docx_with_images(2))
    assert payload["image_count"] == 2
    assert payload["image_send_count"] == 2
    assert payload["image_token"]
    assert len(payload["image_names"]) == 2
    assert payload["image_token"] in IMAGE_STORE


def test_internal_multimodal_sends_image_parts(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    parsed = _upload(client, _docx_with_images(2))

    data = client.post("/api/analyze", json={
        "text": parsed["text"], "answers": {}, "ai_mode": "internal_multimodal",
        "image_token": parsed["image_token"],
    }).get_json()

    assert data["images"]["sent"] == 2
    body = json.loads(_last_body_text())
    content = body["messages"][1]["content"]
    assert isinstance(content, list)
    image_parts = [part for part in content if part.get("type") == "image_url"]
    assert len(image_parts) == 2
    assert image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert any(part.get("type") == "text" for part in content)


def test_internal_text_mode_does_not_send_image_parts(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    parsed = _upload(client, _docx_with_images(1))

    data = client.post("/api/analyze", json={
        "text": parsed["text"], "answers": {}, "ai_mode": "internal_text",
        "image_token": parsed["image_token"],
    }).get_json()

    assert data["images"]["sent"] == 0
    body = json.loads(_last_body_text())
    assert isinstance(body["messages"][1]["content"], str)
    assert "image_url" not in _last_body_text()


def test_external_mode_never_sends_images(client, stub_ai, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", stub_ai)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    parsed = _upload(client, _docx_with_images(2))

    data = client.post("/api/analyze", json={
        "text": parsed["text"], "answers": {}, "mask": True,
        "ai_mode": "external_masked", "image_token": parsed["image_token"],
    }).get_json()

    assert data["images"]["sent"] == 0
    assert "그림을 보내지 않습니다" in data["images"]["notice"]
    assert "image_url" not in _last_body_text()


def test_offline_mode_never_calls_ai_with_images(client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:9")
    parsed = _upload(client, _docx_with_images(1))

    data = client.post("/api/analyze", json={
        "text": parsed["text"], "answers": {}, "ai_mode": "offline_rules",
        "image_token": parsed["image_token"],
    }).get_json()
    assert data["images"]["sent"] == 0
    assert data["llm"]["provider"] == "demo"


def test_unsupported_or_oversized_image_falls_back_to_text(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    # 지원하지 않는 형식(.emf) + 1.5MB를 넘는 png — 둘 다 보내지 않고 텍스트만.
    parsed = _upload(client, _docx_with_images(1, extra={
        "word/media/vector.emf": b"\x01\x00\x00\x00emf",
        "word/media/huge.png": b"\x89PNG" + b"\x00" * (1_500_001),
    }))

    data = client.post("/api/analyze", json={
        "text": parsed["text"], "answers": {}, "ai_mode": "internal_multimodal",
        "image_token": parsed["image_token"],
    }).get_json()

    assert data["images"]["sent"] == 1          # 정상 png 1장만
    body = json.loads(_last_body_text())
    assert len([p for p in body["messages"][1]["content"] if p["type"] == "image_url"]) == 1
    # 남은 그림은 직접 보완하라는 안내가 파싱 경고에 남는다.
    assert any("1장당" in warning for warning in parsed["warnings"])


def test_missing_image_token_falls_back_with_notice(client, stub_ai, monkeypatch):
    monkeypatch.setenv("INTERNAL_AI_BASE_URL", f"{stub_ai}/v1")
    data = client.post("/api/analyze", json={
        "text": DRAFT, "answers": {}, "ai_mode": "internal_multimodal",
        "image_token": "no-such-token",
    }).get_json()
    assert data["images"]["sent"] == 0
    assert "글자만으로 점검" in data["images"]["notice"]
    assert "image_url" not in _last_body_text()


def test_image_parts_are_capped_at_four():
    from app.llm import MAX_IMAGES

    images = [{"name": f"{i}.png", "mime": "image/png", "data": _png((i, 0, 0))}
              for i in range(MAX_IMAGES + 2)]
    parts = LLMClient._image_parts(images)
    assert len(parts) == MAX_IMAGES
