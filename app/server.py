"""Flask 서버 — 화면 4단계에 대응하는 API.

상태는 서버에 저장하지 않는다(프로토타입). 브라우저가 초안·답변·선택을 들고 다니고,
서버는 요청마다 계산만 한다. 덕분에 서버를 껐다 켜도 사용자가 쓰던 화면이 유지된다.
예외는 '업로드한 규정 PDF'뿐이며, 메모리에만 두고 재시작하면 사라진다.
"""

from __future__ import annotations

import io
import secrets
import time
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file

from . import ai_modes, export, gap, internal_terms, masking, terms
from .checklist import DIMENSIONS
from .content import SAMPLE_DRAFT, SAMPLE_NOTICE, TEMPLATE_TEXT
from .llm import LLMClient
from .parsers import ParseError, parse_bytes, parse_pasted

BASE_DIR = Path(__file__).resolve().parent
SAMPLE_DIR = BASE_DIR / "samples"
KEPCO_PDF = SAMPLE_DIR / "regulation" / "kepco_basic_supply_terms.pdf"
KEPCO_SOURCE = (
    "https://www.easylaw.go.kr/CSP/FlDownload.laf?flSeq=1776753697728"
    "(법제처 찾기쉬운 생활법령정보 게시본, 한국전력공사 기본공급약관 2026. 4. 1 시행본)"
)
MAX_UPLOAD = 25 * 1024 * 1024

#: 업로드한 문서에서 뽑은 그림 보관소(파일 토큰 -> {images, created}).
#: 화면은 그림 바이트를 들고 다니지 않고 `image_token`만 갖고, 분석할 때 서버가 찾아 쓴다.
#: 업로드한 규정과 같이 메모리에만 두고 재시작하면 사라진다(그때는 글자만으로 점검).
IMAGE_STORE: dict = {}
IMAGE_TTL = 30 * 60          # 30분
IMAGE_MAX_ENTRIES = 8

#: 외부 AI 모드에서 마스킹을 강제했을 때 화면에 보여 줄 안내.
MASK_FORCED_NOTICE = "외부 AI로 보낼 때는 항목과 무관하게 항상 개인정보를 가린 사본만 전송합니다(가림을 끌 수 없습니다)."


def _store_images(images: list) -> str:
    """그림 목록을 메모리에 잠시 두고 토큰을 돌려준다(오래된 항목·초과분은 버린다)."""
    now = time.time()
    for key in [k for k, v in IMAGE_STORE.items() if now - v["created"] > IMAGE_TTL]:
        IMAGE_STORE.pop(key, None)
    while len(IMAGE_STORE) >= IMAGE_MAX_ENTRIES:
        oldest = min(IMAGE_STORE, key=lambda k: IMAGE_STORE[k]["created"])
        IMAGE_STORE.pop(oldest, None)
    token = secrets.token_urlsafe(12)
    IMAGE_STORE[token] = {"images": list(images), "created": now}
    return token


def _images_for(token) -> tuple:
    """(그림 목록, 안내문) — 없거나 만료되면 빈 목록과 이유를 돌려준다(예외를 던지지 않는다)."""
    entry = IMAGE_STORE.get(str(token or ""))
    if not entry:
        return [], "이 문서에서 뽑아 둔 그림을 찾지 못해 글자만으로 점검했습니다(서버가 다시 시작되었거나 30분이 지났습니다)."
    if time.time() - entry["created"] > IMAGE_TTL:
        IMAGE_STORE.pop(str(token), None)
        return [], "그림 보관 시간(30분)이 지나 글자만으로 점검했습니다. 파일을 다시 올리면 그림도 함께 보냅니다."
    return entry["images"], ""


HANDOVER_SAMPLES = [
    ("md", "handover_sample.md", "마크다운(.md)"),
    ("docx", "handover_sample.docx", "워드(.docx)"),
    ("hwpx", "handover_sample.hwpx", "한글(.hwpx)"),
    ("pdf", "handover_sample.pdf", "PDF(.pdf)"),
]

UPLOADED: dict = {}


def create_app() -> Flask:
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD
    app.json.ensure_ascii = False

    cache: dict = {}

    def builtin_regulation() -> terms.Regulation:
        if "kepco" not in cache:
            data = KEPCO_PDF.read_bytes()
            parsed = parse_bytes(KEPCO_PDF.name, data)
            cache["kepco"] = terms.parse_regulation(
                parsed, reg_id="kepco", name="한국전력공사 기본공급약관",
                source_url=KEPCO_SOURCE,
                note="전기사업법 제16조에 따라 한전이 공급조건을 정한 공개 약관. 조항 번호와 쪽수는 PDF 원문 기준.",
                version_label=parsed.meta.get("version_label", ""),
            )
        return cache["kepco"]

    def regulation_list() -> list:
        items = [builtin_regulation().summary()]
        items.extend(reg.summary() for reg in UPLOADED.values())
        return items

    # ------------------------------------------------------------------
    # 화면
    # ------------------------------------------------------------------
    @app.get("/")
    def index():
        return render_template(
            "index.html",
            llm=LLMClient().describe(),
            ai_mode_list=ai_modes.mode_list(),
            ai_default=ai_modes.default_key(),
            checklist=[
                {
                    "key": d.key, "label": d.label, "summary": d.summary,
                    "guide": d.guide, "misses": list(d.misses), "example": d.example,
                }
                for d in DIMENSIONS
            ],
            sample_notice=SAMPLE_NOTICE,
        )

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    @app.get("/api/health")
    def health():
        return jsonify({
            "status": "ok",
            "llm": LLMClient().describe(),
            "samples": {
                "handover": [{"format": f, "filename": n, "label": l,
                              "url": f"/api/samples/handover/{f}"} for f, n, l in HANDOVER_SAMPLES],
                "regulations": regulation_list(),
            },
            "template_available": True,
            "ai": {
                "modes": ai_modes.mode_list(),
                "default": ai_modes.default_key(),
                "notice": ai_modes.UNAVAILABLE_NOTICE,
            },
            "terms": {
                "internal": internal_terms.describe(),
                "notice": internal_terms.UNAVAILABLE_NOTICE,
                "sources": ["internal", "pdf"],
            },
        })

    # ------------------------------------------------------------------
    # AI 연결 모드 / 연결 확인
    # ------------------------------------------------------------------
    @app.get("/api/ai/modes")
    def ai_modes_index():
        return jsonify({
            "modes": ai_modes.mode_list(),
            "default": ai_modes.default_key(),
            "notice": ai_modes.UNAVAILABLE_NOTICE,
        })

    @app.post("/api/ai/check")
    def ai_connection_check():
        payload = request.get_json(silent=True) or {}
        mode = (payload.get("mode") or ai_modes.default_key()).strip()
        endpoint = payload.get("endpoint")
        if endpoint is not None:
            endpoint = str(endpoint)
        return jsonify(ai_modes.check(mode, endpoint=endpoint))

    @app.get("/api/template")
    def template():
        return jsonify({
            "text": TEMPLATE_TEXT,
            "checklist": [
                {"key": d.key, "label": d.label, "summary": d.summary, "guide": d.guide,
                 "misses": list(d.misses), "example": d.example}
                for d in DIMENSIONS
            ],
        })

    @app.get("/api/samples/handover/<fmt>")
    def handover_sample(fmt: str):
        for key, filename, _label in HANDOVER_SAMPLES:
            if key == fmt:
                path = SAMPLE_DIR / filename
                if not path.exists():
                    return jsonify({"error": "샘플 파일이 없습니다."}), 404
                return send_file(path, as_attachment=True, download_name=filename)
        return jsonify({"error": "지원하지 않는 형식입니다."}), 404

    @app.get("/api/samples/handover-text")
    def handover_sample_text():
        return jsonify({"text": SAMPLE_DRAFT, "notice": SAMPLE_NOTICE})

    @app.get("/api/samples/regulation/<reg_id>")
    def regulation_file(reg_id: str):
        path = KEPCO_PDF if reg_id == "kepco" else None
        if path and path.exists():
            return send_file(path, as_attachment=True, download_name="한국전력공사_기본공급약관.pdf")
        return jsonify({"error": "파일을 찾을 수 없습니다."}), 404

    @app.post("/api/parse")
    def parse_upload():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return jsonify({"error": "파일이 없습니다."}), 400
        data = upload.read()
        if len(data) > MAX_UPLOAD:
            return jsonify({"error": "파일이 너무 큽니다(최대 25MB)."}), 413
        try:
            parsed = parse_bytes(upload.filename, data)
        except ParseError as exc:
            return jsonify({"error": str(exc)}), 400
        payload = parsed.to_dict()
        if parsed.images:
            # 그림 바이트는 응답에 싣지 않는다(용량). 토큰만 주고 2단계 분석 때 서버가 찾는다.
            payload["image_token"] = _store_images(parsed.images)
            payload["image_names"] = [item.get("name", "") for item in parsed.images]
        return jsonify(payload)

    @app.post("/api/paste")
    def parse_paste():
        payload = request.get_json(silent=True) or {}
        text = (payload.get("text") or "").strip()
        if not text:
            return jsonify({"error": "붙여넣은 내용이 비어 있습니다."}), 400
        return jsonify(parse_pasted(text).to_dict())

    @app.post("/api/mask")
    def mask_preview():
        payload = request.get_json(silent=True) or {}
        text = payload.get("text") or ""
        masked = masking.mask_text(text)
        mode = (payload.get("ai_mode") or ai_modes.default_key()).strip()
        # 외부 모드는 화면 토글과 무관하게 가린 사본만 보여 준다(전송될 내용과 일치).
        forced = ai_modes.is_external(mode)
        enabled = bool(payload.get("mask", True)) or forced
        return jsonify({
            "report": masking.mask_report(masked),
            "preview": (masked.text if enabled else text)[:600],
            "masked_count": masked.total,
            "enabled": enabled,
            "forced": forced,
            "notice": MASK_FORCED_NOTICE if forced else "",
            "llm_active": ai_modes.config_for(mode).get("provider") != "demo",
        })

    @app.post("/api/analyze")
    def analyze():
        payload = request.get_json(silent=True) or {}
        text = (payload.get("text") or "").strip()
        if len(text) < 20:
            return jsonify({"error": "분석할 내용이 너무 짧습니다. 초안을 20자 이상 입력해 주세요."}), 400
        answers = payload.get("answers") or {}
        mode = (payload.get("ai_mode") or ai_modes.default_key()).strip()
        if mode not in ai_modes.MODE_MAP:
            mode = "offline_rules"
        mode_info = ai_modes.get(mode) or {}

        # 서버 측 강제(2026-12-09 보안 감사): 외부로 나가는 모드는 화면의 가림 스위치를
        # 끄고 보내도 항상 가린 사본만 나간다. 사내 AI 모드는 사내망 안이므로 토글을 존중한다.
        mask_forced = ai_modes.is_external(mode)
        mask_enabled = bool(payload.get("mask", True)) or mask_forced

        masked = masking.mask_text(text)
        llm_config = ai_modes.config_for(mode)

        # 그림은 '글자와 그림을 함께 읽는' 모드에서, 실제 AI가 붙어 있을 때만 보낸다.
        # (AI 미연결·규칙 모드에서는 절대 그림 경로를 타지 않는다. 외부 모드는 reads_images=False)
        images, image_notice = [], ""
        has_token = bool(payload.get("image_token"))
        if mode_info.get("reads_images") and llm_config.get("provider") != "demo":
            if has_token:
                images, image_notice = _images_for(payload.get("image_token"))
                if not images and not image_notice:
                    image_notice = "이 문서에서 AI에 보낼 수 있는 그림을 찾지 못해 글자만으로 점검했습니다."
        elif has_token:
            if mask_forced:
                image_notice = ("외부 AI로는 그림을 보내지 않습니다(글자만 전송). "
                                "그림 속 내용은 2단계에서 직접 보완해 주세요.")
            else:
                image_notice = ("이 모드에서는 그림을 AI에 보내지 않습니다(글자만 전송). "
                                "그림 속 내용은 2단계에서 직접 보완해 주세요.")

        result = gap.analyze(
            text,
            answers=answers,
            llm=LLMClient(llm_config),
            masked_text=masked.text if mask_enabled else text,
            images=images,
        )
        result["ai"] = ai_modes.describe(mode)
        result["masking"] = {
            "enabled": mask_enabled,
            "forced": mask_forced,
            "notice": MASK_FORCED_NOTICE if mask_forced else "",
            "report": masking.mask_report(masked),
            "preview": (masked.text if mask_enabled else text)[:600],
        }
        result["images"] = {
            "available": has_token,
            "sent": len(images),
            "names": [item.get("name", "") for item in images],
            "notice": image_notice,
        }
        return jsonify(result)

    @app.get("/api/regulations")
    def regulations():
        return jsonify({"items": regulation_list()})

    @app.post("/api/regulations")
    def upload_regulation():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return jsonify({"error": "파일이 없습니다."}), 400
        data = upload.read()
        try:
            parsed = parse_bytes(upload.filename, data)
        except ParseError as exc:
            return jsonify({"error": str(exc)}), 400
        reg_id = f"up-{int(time.time() * 1000)}"
        name = (request.form.get("name") or Path(upload.filename).stem).strip()
        reg = terms.parse_regulation(parsed, reg_id=reg_id, name=name, uploaded=True,
                                     note="사용자가 올린 규정 파일", version_label=parsed.meta.get("version_label", ""))
        if not reg.units:
            return jsonify({"error": "규정 파일에서 조문을 찾지 못했습니다."}), 400
        UPLOADED[reg_id] = reg
        return jsonify({"regulation": reg.summary()})

    # ------------------------------------------------------------------
    # 3단계 — 사내 표준약관 AI 연결 (선택) / 규정 PDF (기본·폴백)
    # ------------------------------------------------------------------
    @app.get("/api/terms/status")
    def terms_status():
        """3단계가 쓸 수 있는 두 경로의 현재 상태. 호출은 하지 않고 설정만 본다."""
        items = regulation_list()
        return jsonify({
            "internal": internal_terms.describe(),
            "pdf": {
                "items": items,
                "default_id": items[0]["id"] if items else "",
                "label": "규정 파일 업로드 / 내장 샘플",
            },
            "sources": ["internal", "pdf"],
            "notice": internal_terms.UNAVAILABLE_NOTICE,
            "disclaimer": terms.DISCLAIMER,
        })

    @app.post("/api/terms/check")
    def terms_connection_check():
        """사내 표준약관 AI 주소의 연결을 확인한다(화면에서 넣은 주소도 여기로)."""
        payload = request.get_json(silent=True) or {}
        endpoint = payload.get("endpoint")
        if endpoint is not None:
            endpoint = str(endpoint)
        return jsonify(internal_terms.check(endpoint))

    @app.post("/api/terms")
    def match_terms():
        payload = request.get_json(silent=True) or {}
        text = (payload.get("text") or "").strip()
        source = (payload.get("source") or "pdf").strip()
        reg_id = payload.get("regulation_id") or "kepco"
        if not text:
            return jsonify({"error": "인수인계 초안이 비어 있습니다."}), 400

        if source == "internal":
            endpoint = payload.get("endpoint")
            try:
                result = internal_terms.match(
                    text,
                    endpoint_value=(str(endpoint) if endpoint is not None else None),
                    mask=bool(payload.get("mask", False)),
                )
            except internal_terms.TermsAIError as exc:
                # 화면은 이 응답을 그대로 받아 '다시 연결 / PDF로 진행' 카드를 띄운다.
                return jsonify({
                    "ok": False,
                    "source": "internal",
                    "status": exc.status,
                    "notice": internal_terms.UNAVAILABLE_NOTICE,
                    "message": internal_terms.UNAVAILABLE_NOTICE,
                    "reason": exc.reason,
                    "endpoint": internal_terms.endpoint(),
                    "retry_label": "사내 표준약관 AI 다시 연결하기",
                    "fallback_label": "규정 파일 업로드로 진행하기",
                })
            return jsonify(result)

        if source not in ("pdf", ""):
            return jsonify({"error": "알 수 없는 근거 경로입니다."}), 400
        if reg_id == "kepco":
            reg = builtin_regulation()
        elif reg_id in UPLOADED:
            reg = UPLOADED[reg_id]
        else:
            return jsonify({"error": "규정을 찾을 수 없습니다. 다시 선택해 주세요."}), 404
        result = terms.match_units(reg, text)
        result["regulation"] = reg.summary()
        result["source"] = "pdf"
        result["ok"] = True
        return jsonify(result)

    @app.post("/api/export")
    def export_document():
        payload = request.get_json(silent=True) or {}
        text = (payload.get("text") or "").strip()
        analysis = payload.get("analysis") or {}
        meta = payload.get("meta") or {}
        terms_result = payload.get("terms") or None
        image_note = (payload.get("image_note") or "").strip()
        try:
            image_count = int(payload.get("image_count") or 0)
        except (TypeError, ValueError):
            image_count = 0
        if not text:
            return jsonify({"error": "내보낼 초안이 없습니다."}), 400
        markdown, plain = export.build(meta, text, analysis, terms_result,
                                       image_note=image_note, image_count=image_count)
        return jsonify({
            "markdown": markdown,
            "text": plain,
            "filename": export.filename(meta),
        })

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify({"error": "파일이 너무 큽니다(최대 25MB)."}), 413

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=False)
