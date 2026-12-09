/* 인수인계서 AI 프로토타입 — 화면 로직 (프레임워크 없이 동작) */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  step: 1,
  text: "",
  source: null,          // {filename, kind, warnings, image_count, ...}
  answers: {},           // qid -> {text, skipped}
  analysis: null,
  mask: true,
  maskReport: null,
  regulationId: "kepco",
  regulations: [],
  terms: null,
  exportDoc: null,
  focusDimension: null,
  questionFilter: "all",
  questionScope: "all",      // "all" | "core" — 상단 '전체 질문 / 핵심 질문만'
  openIds: new Set(),      // 답변한 카드를 펼쳐 둔 질문 id(기본은 접힘)
  aiMode: window.__AI_DEFAULT__ || "offline_rules",
  aiCheck: null,
  aiEndpoint: "",
  aiEndpointOpen: false,
  termsSource: "pdf",       // "pdf" | "internal"
  termsSourceReady: false,
  termsInternal: null,      // /api/terms/status 의 internal 설명
  termsCheck: null,         // /api/terms/check 결과
  termsEndpoint: "",
  termsEndpointOpen: false,
  termsMask: false,
  imageNote: "",
  imageSent: 0,          // 분석할 때 AI에 함께 보낸 그림 수(사내 AI '텍스트+그림' 모드)
  imageMessage: "",      // 그림 전송에 대한 서버 안내(폴백·외부 차단 등)
};

const STEP_LABELS = ["시작", "빈틈 점검", "규정·매뉴얼 근거", "내보내기"];

// 질문 카드별 '답변 저장' 디바운서 — 단계를 옮기거나 문서를 만들기 전에 모아서 비운다.
const answerSaves = new Map();

/* ------------------------------------------------------------------ */
/* 공통 유틸                                                           */
/* ------------------------------------------------------------------ */

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function debounce(fn, wait) {
  let timer = null;
  let lastArgs = [];
  const wrapped = (...args) => {
    lastArgs = args;
    clearTimeout(timer);
    timer = setTimeout(() => { timer = null; fn(...lastArgs); }, wait);
  };
  // 대기 중인 호출을 버리거나(cancel), 기다리지 않고 지금 실행한다(flush).
  // 답변 저장이 0.7초 늦게 반영되면 화면 요약과 내보낸 문서의 숫자가 서로 달라지므로,
  // 단계를 옮기거나 문서를 만들기 전에 flush 로 먼저 저장한다.
  wrapped.cancel = () => { clearTimeout(timer); timer = null; };
  wrapped.pending = () => timer !== null;
  wrapped.flush = () => {
    if (timer === null) return null;
    clearTimeout(timer);
    timer = null;
    return fn(...lastArgs);
  };
  return wrapped;
}

let toastTimer = null;
function toast(message) {
  let el = $(".toast");
  if (!el) {
    el = document.createElement("div");
    el.className = "toast";
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.classList.add("is-on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("is-on"), 1800);
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `요청 실패 (${response.status})`);
  return data;
}

/* ------------------------------------------------------------------ */
/* AI 연결 환경                                                        */
/* ------------------------------------------------------------------ */

const AI_MODES = window.__AI_MODES__ || [];

function currentMode() {
  return AI_MODES.find((mode) => mode.key === state.aiMode)
    || AI_MODES[AI_MODES.length - 1]
    || { key: "offline_rules", label: "AI 미연결", needs: "none", reads_images: false };
}

function syncModeControls() {
  $$('input[name="ai-mode"]').forEach((input) => { input.checked = input.value === state.aiMode; });
  $$(".ai-option").forEach((label) => {
    label.classList.toggle("is-selected", label.querySelector("input")?.value === state.aiMode);
  });
}

function setAiStatus(kind, text) {
  const badge = $("#ai-mode-status");
  if (!badge) return;
  badge.className = `ai-status is-${kind}`;
  $("#ai-mode-status-text").textContent = text;
}

function renderAiDetail() {
  const box = $("#ai-mode-detail");
  if (!box) return;
  const mode = currentMode();
  const endpoint = state.aiCheck?.ok && state.aiCheck.endpoint ? state.aiCheck.endpoint : "";
  box.innerHTML = `<b>${esc(mode.summary || "")}</b><span>${esc(mode.privacy || "")}</span>`
    + (endpoint ? `<span title="${esc(endpoint)}">· ${esc(endpoint)}</span>` : "");
}

function updateModeBadge() {
  const badge = $("#mode-badge");
  if (!badge) return;
  const mode = currentMode();
  $("#mode-label").textContent = mode.label || "AI 미연결";
  badge.title = `${mode.label || ""} · ${mode.summary || ""}`;
  badge.classList.toggle("is-off", state.aiMode === "offline_rules");
  badge.classList.toggle("is-fail", !!state.aiCheck && !state.aiCheck.ok);
}

function selectAiMode(key, { check = true, endpoint = null } = {}) {
  if (!AI_MODES.some((mode) => mode.key === key)) return;
  state.aiMode = key;
  state.aiCheck = null;
  state.imageSent = 0;
  state.imageMessage = "";
  syncModeControls();
  renderAiDetail();
  updateModeBadge();
  syncMaskLock();                  // 외부 모드면 가림 스위치를 잠근다(서버 규칙과 일치)
  updatePrivacyNote(state.maskReport);
  renderImageNotice();
  if (state.text.trim()) refreshMaskPreview();   // 전송될 사본 미리보기도 모드에 맞게
  if (check) runAiCheck(endpoint);
}

/**
 * 가림 스위치 잠금 — 외부 AI 모드는 서버가 마스킹을 강제하므로 화면도 끌 수 없게 한다.
 * (화면에서 끌 수 있는데 서버가 무시하면 UI와 규칙이 어긋나 보인다)
 */
function syncMaskLock() {
  const mode = currentMode();
  const forced = !!mode.external;
  const toggle = $("#mask-toggle");
  const note = $("#mask-lock-note");
  const box = $(".mask-box");
  if (toggle) {
    if (forced) {
      toggle.checked = true;
      toggle.disabled = true;
      state.mask = true;
    } else {
      toggle.disabled = false;
    }
  }
  if (box) box.classList.toggle("is-locked", forced);
  if (note) {
    note.hidden = !forced;
    note.textContent = forced
      ? "외부 AI로 보낼 때는 항상 개인정보를 가립니다 — 이 모드에서는 가림을 끌 수 없습니다."
      : "";
  }
}

let aiCheckToken = 0;

async function runAiCheck(endpoint) {
  const mode = currentMode();
  if (!mode.key) return;
  const token = ++aiCheckToken;

  if (mode.needs === "none") {
    state.aiCheck = { mode: mode.key, ok: true, status: "ready",
      message: "AI 없이 기본 규칙 점검으로 진행합니다." };
    setAiStatus("off", "AI 미연결 · 규칙 점검");
    renderAiNotice(null);
    renderAiDetail();
    updateModeBadge();
    return;
  }

  setAiStatus("check", "연결 확인 중…");
  try {
    const data = await api("/api/ai/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: mode.key, endpoint: endpoint || undefined }),
    });
    if (token !== aiCheckToken) return;
    state.aiCheck = data;
    if (data.ok) {
      setAiStatus("on", "연결됨");
      renderAiNotice(null);
      toast(data.message || "AI 연결을 확인했습니다");
    } else {
      setAiStatus("fail", "연결 안 됨");
      renderAiNotice(data);
    }
  } catch (error) {
    if (token !== aiCheckToken) return;
    state.aiCheck = { ok: false, message: "연동할 수 있는 AI를 찾지 못하였어요.", reason: error.message };
    setAiStatus("fail", "연결 안 됨");
    renderAiNotice(state.aiCheck);
  }
  renderAiDetail();
  updateModeBadge();
  syncMaskLock();
  updatePrivacyNote(state.maskReport);
  renderImageNotice();
}

function renderAiNotice(data) {
  const box = $("#ai-notice");
  if (!box) return;
  if (!data) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const mode = currentMode();
  const endpointValue = state.aiEndpoint || "";
  const showEndpoint = mode.needs === "internal" && (state.aiEndpointOpen || !!endpointValue);
  box.hidden = false;
  box.innerHTML = `
    <div class="ai-notice" role="status">
      <div class="ai-notice-head">
        <span class="ai-notice-mark">!</span>
        <div>
          <strong>${esc(data.message || "연동할 수 있는 AI를 찾지 못하였어요.")}</strong>
          ${data.reason ? `<p class="muted small">${esc(data.reason)}</p>` : ""}
        </div>
      </div>
      ${mode.external ? `<p class="ai-notice-privacy">${esc(mode.privacy || "")}</p>` : ""}
      <div class="ai-notice-actions">
        <button type="button" class="btn ghost" data-ai-action="retry">${esc(mode.retry_label || "다시 연결하기")}</button>
        ${mode.key !== "external_masked" ? `<button type="button" class="btn ghost" data-ai-action="external">외부 AI 연동으로 진행하기</button>` : ""}
        <button type="button" class="btn" data-ai-action="offline">AI 없이 기본 점검으로 계속하기</button>
      </div>
      ${mode.needs === "internal" ? `
      <div class="ai-endpoint-row" ${showEndpoint ? "" : "hidden"}>
        <label class="field-label" for="ai-endpoint">사내 AI 주소</label>
        <div class="endpoint-line">
          <input id="ai-endpoint" type="text" inputmode="url" placeholder="http://ai.internal/v1" value="${esc(endpointValue)}" />
          <button type="button" class="btn ghost" data-ai-action="test">연결 확인</button>
        </div>
        <p class="muted small">관리자에게 받은 주소를 넣고 연결을 확인하면 그 주소로 점검을 시도합니다. 주소를 모르면 'AI 없이 기본 점검'으로 진행하세요.</p>
      </div>` : ""}
    </div>`;

  const input = $("#ai-endpoint");
  if (input) {
    input.addEventListener("input", () => { state.aiEndpoint = input.value; });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        runAiCheck(input.value.trim());
      }
    });
  }
}

$("#ai-notice").addEventListener("click", (event) => {
  const button = event.target.closest("[data-ai-action]");
  if (!button) return;
  const action = button.dataset.aiAction;
  const input = $("#ai-endpoint");

  if (action === "offline") {
    selectAiMode("offline_rules");
    toast("AI 없이 기본 점검으로 진행합니다");
    return;
  }
  if (action === "external") {
    state.aiEndpointOpen = false;
    selectAiMode("external_masked");
    toast("개인정보를 가린 사본만 외부로 전송됩니다");
    return;
  }
  if (action === "retry") {
    // 주소 입력이 닫혀 있으면 먼저 열고 포커스를 준다. 다시 누르면 그 주소로 재시도한다.
    if (input && !state.aiEndpointOpen && !state.aiEndpoint) {
      state.aiEndpointOpen = true;
      renderAiNotice(state.aiCheck || { message: "연동할 수 있는 AI를 찾지 못하였어요.", reason: "" });
      $("#ai-endpoint")?.focus();
      return;
    }
    runAiCheck(input ? input.value.trim() : undefined);
    return;
  }
  if (action === "test") runAiCheck(input ? input.value.trim() : undefined);
});

$$('input[name="ai-mode"]').forEach((input) => {
  input.addEventListener("change", () => {
    state.aiEndpointOpen = false;
    selectAiMode(input.value);
  });
});

/* ------------------------------------------------------------------ */
/* 단계 이동                                                           */
/* ------------------------------------------------------------------ */

function canGoNext() {
  if (state.step === 1) return state.text.trim().length >= 20;
  return state.step < 4;
}

function setStep(step) {
  state.step = step;
  $$(".panel").forEach((panel) => panel.classList.toggle("is-active", panel.id === `panel-${step}`));
  $$(".step").forEach((el) => {
    const index = Number(el.dataset.step);
    el.classList.toggle("is-active", index === step);
    el.classList.toggle("is-done", index < step);
  });
  const prev = $("#btn-prev");
  const next = $("#btn-next");
  prev.disabled = step === 1;
  next.disabled = !canGoNext();
  const labels = ["빈틈 점검 →", "규정 근거 확인 →", "내보내기 →"];
  next.textContent = labels[step - 1] || "다음";
  if (step === 4) next.style.visibility = "hidden";
  else next.style.visibility = "visible";

  if (step === 1) $("#step-hint").textContent = "초안을 올리거나 붙여넣으면 다음 단계로 갈 수 있습니다.";
  if (step === 2) $("#step-hint").textContent = "질문에 답하면 커버리지가 올라갑니다. 답을 모르면 건너뛰어도 됩니다.";
  if (step === 3) $("#step-hint").textContent = "규정·매뉴얼 근거 연결은 선택 사항입니다. 근거 자료가 없으면 건너뛰고 바로 내보내도 됩니다.";
  if (step === 4) $("#step-hint").textContent = "문서를 생성하고 .md / .txt로 내려받으세요.";
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ------------------------------------------------------------------ */
/* 1단계                                                               */
/* ------------------------------------------------------------------ */

const draftInput = $("#draft-input");

function syncDraft() {
  state.text = draftInput.value;
  $("#btn-next").disabled = !canGoNext();
}

draftInput.addEventListener("input", () => {
  syncDraft();
  refreshMaskPreview();
});

const refreshMaskPreview = debounce(async () => {
  const panel = $("#mask-report");
  if (!state.text.trim()) { panel.innerHTML = ""; return; }
  try {
    const data = await api("/api/mask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: state.text, mask: state.mask, ai_mode: state.aiMode }),
    });
    state.maskReport = data;
    renderMaskReport(data);
    updatePrivacyNote(data);
  } catch (error) {
    panel.innerHTML = `<span class="muted small">미리보기를 만들지 못했습니다: ${esc(error.message)}</span>`;
  }
}, 500);

function renderMaskReport(data) {
  const panel = $("#mask-report");
  const mode = currentMode();
  if (!state.mask) {
    panel.innerHTML = mode.external
      ? `<span class="muted small">외부 AI로 보낼 때는 항상 가린 사본만 전송됩니다.</span>`
      : `<span class="muted small">가림을 끄면 전화번호·이메일이 그대로 사내 AI에 전송됩니다(사내망 안).</span>`;
    return;
  }
  if (!data.report || !data.report.findings.length) {
    panel.innerHTML = `<span class="muted small">가릴 개인정보가 발견되지 않았습니다.</span>`;
    return;
  }
  const chips = data.report.findings
    .map((f) => `<span class="chip">${esc(f.label)} ${f.count}건</span>`)
    .join("");
  const contexts = data.report.findings.flatMap((f) => f.contexts.map((c) => `<div>· ${esc(c)}</div>`)).join("");
  panel.innerHTML = `
    <div><strong>${esc(data.report.summary)}</strong> 가려집니다.</div>
    <div class="chips">${chips}</div>
    <details><summary>LLM에 보내질 문장 미리보기</summary>
      <pre>${esc(data.preview || "")}</pre>
      <div class="small muted" style="margin-top:6px">${contexts}</div>
    </details>`;
}

function updatePrivacyNote(data) {
  const note = $("#privacy-note");
  if (!note) return;
  const mode = currentMode();
  if (!mode.key || mode.key === "offline_rules") {
    note.textContent = "입력한 내용은 외부로 전송되지 않습니다";
    return;
  }
  if (mode.external) {
    // 외부 AI 모드는 서버가 마스킹을 강제한다 — '원문 전송' 상태는 있을 수 없다.
    const count = data?.masked_count ?? state.maskReport?.masked_count ?? 0;
    note.textContent = count
      ? `외부 AI로는 개인정보 ${count}건을 가린 사본만 전송`
      : "외부 AI로는 가린 사본만 전송(가림 끌 수 없음)";
    return;
  }
  note.textContent = mode.reads_images && state.imageSent
    ? `사내망 안에서 처리 · 그림 ${state.imageSent}장 포함`
    : "사내망 안에서만 처리";
}

function setText(text, meta = {}) {
  draftInput.value = text;
  state.text = text;
  state.source = meta;
  state.imageNote = "";
  state.imageSent = 0;
  state.imageMessage = "";
  $("#btn-next").disabled = !canGoNext();
  renderImageNotice();
  refreshMaskPreview();
}

/* 파일 업로드 */
const dropzone = $("#dropzone");
const fileInput = $("#file-input");

["dragenter", "dragover"].forEach((type) => {
  dropzone.addEventListener(type, (event) => {
    event.preventDefault();
    dropzone.classList.add("is-over");
  });
});
["dragleave", "drop"].forEach((type) => {
  dropzone.addEventListener(type, (event) => {
    event.preventDefault();
    dropzone.classList.remove("is-over");
  });
});
dropzone.addEventListener("drop", (event) => {
  const file = event.dataTransfer.files?.[0];
  if (file) uploadFile(file);
});
fileInput.addEventListener("change", () => {
  const file = fileInput.files?.[0];
  if (file) uploadFile(file);
});

async function uploadFile(file) {
  const status = $("#file-status");
  const warnings = $("#parse-warnings");
  status.textContent = `${file.name} 읽는 중…`;
  warnings.innerHTML = "";
  const form = new FormData();
  form.append("file", file);
  try {
    const data = await api("/api/parse", { method: "POST", body: form });
    setText(data.text, data);
    const images = data.image_count ? ` · 그림 ${data.image_count}장` : "";
    status.innerHTML = `<strong>${esc(data.filename)}</strong> · ${esc(kindLabel(data.kind))} · ${data.char_count.toLocaleString()}자 · ${data.line_count.toLocaleString()}줄${images}`;
    warnings.innerHTML = (data.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("");
    toast(data.image_count ? `초안을 불러왔습니다 · 그림 ${data.image_count}장 감지` : "초안을 불러왔습니다");
  } catch (error) {
    status.textContent = "";
    warnings.innerHTML = `<li>${esc(error.message)}</li>`;
  }
}

function kindLabel(kind) {
  return { pdf: "PDF", docx: "워드", hwpx: "한글(hwpx)", hwp: "한글(hwp)", text: "텍스트" }[kind] || kind;
}

/* ------------------------------------------------------------------ */
/* 그림 감지 안내 (2단계)                                              */
/* ------------------------------------------------------------------ */

function sourceImageCount() {
  return Number(state.source?.image_count || 0);
}

function renderImageNotice() {
  const box = $("#image-notice");
  if (!box) return;
  const count = sourceImageCount();
  if (!count) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  const mode = currentMode();

  if (mode.reads_images) {
    const sent = state.imageSent
      ? `<span class="image-badge-note">지금 AI에 그림 ${state.imageSent}장을 함께 보냈습니다.</span>`
      : "";
    box.innerHTML = `<div class="image-badge">
      <span class="image-badge-mark">그림 감지</span>
      <span>그림 ${count}장 감지됨 — 이 모드는 글자와 그림을 함께 읽는 AI에 보냅니다.</span>
      ${sent}
      <span class="image-badge-warn">그림 속 글자는 개인정보 가림(마스킹) 대상이 아닙니다. 그림에 주민번호·연락처가 보이면 직접 가린 뒤 올려 주세요.</span>
    </div>`;
    return;
  }

  const reason = mode.external
    ? `외부 AI로는 그림을 보내지 않습니다(글자만 전송).`
    : `현재 모드에서는 그림 속 표기·글자를 읽을 수 없으니`;
  const message = state.imageMessage
    ? `<p class="muted small">${esc(state.imageMessage)}</p>`
    : "";
  box.innerHTML = `<div class="image-card">
    <div class="image-card-head">
      <span class="image-chip">그림 ${count}장</span>
      <strong>그림 속 내용은 직접 한 줄로 보완해 주세요</strong>
    </div>
    <p class="image-card-text">문서에서 그림 ${count}장이 감지되었어요. ${reason} 그림에 표시된 핵심 내용을 아래에 간단히 적어 주세요.</p>
    ${message}
    <textarea id="image-note" rows="3" placeholder="예) 3쪽 조직도 — 계약팀 3명 · 요금팀 5명 / 5쪽 화면 캡처 — 신청 메뉴는 [고객지원 &gt; 계약변경]">${esc(state.imageNote)}</textarea>
    <div class="image-card-foot">
      <span class="muted small">적은 내용은 4단계 문서에 '그림 속 내용 보완'으로 함께 들어갑니다.</span>
      <span class="saved" id="image-note-saved"></span>
    </div>
  </div>`;

  const note = $("#image-note");
  note.addEventListener("input", () => {
    state.imageNote = note.value;
    const saved = $("#image-note-saved");
    saved.textContent = "저장됨";
    clearTimeout(state.imageSavedTimer);
    state.imageSavedTimer = setTimeout(() => { saved.textContent = ""; }, 1400);
  });
  autosize(note);
}

/* 샘플·템플릿 */
$("#btn-sample").addEventListener("click", async () => {
  try {
    const data = await api("/api/samples/handover-text");
    setText(data.text, { filename: "가상 샘플 인수인계서", kind: "text", warnings: [] });
    $("#file-status").innerHTML = "<strong>가상 샘플</strong> · 실제 기관 자료가 아닙니다";
    $("#parse-warnings").innerHTML = "";
    toast("가상 샘플을 불러왔습니다");
  } catch (error) {
    toast(error.message);
  }
});

$("#btn-template").addEventListener("click", async () => {
  try {
    const data = await api("/api/template");
    setText(data.text, { filename: "표준 템플릿", kind: "text", warnings: [] });
    $("#file-status").innerHTML = "<strong>인수인계서 표준 템플릿</strong> · 12개 항목 뼈대";
    $("#parse-warnings").innerHTML = "";
    toast("표준 템플릿을 열었습니다");
    $$(".guide-item").forEach((item) => item.removeAttribute("open"));
  } catch (error) {
    toast(error.message);
  }
});

/* 탭 */
$$(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    $$(".tab").forEach((t) => t.classList.toggle("is-active", t === tab));
    $$(".tab-panel").forEach((panel) => panel.classList.toggle("is-active", panel.id === `tab-${tab.dataset.tab}`));
  });
});

$("#mask-toggle").addEventListener("change", (event) => {
  state.mask = event.target.checked;
  refreshMaskPreview();
});

$("#btn-prev").addEventListener("click", async () => {
  if (state.step <= 1) return;
  await flushAnswerEdits();
  setStep(state.step - 1);
});
$("#btn-next").addEventListener("click", async () => {
  if (!canGoNext()) return;
  const next = state.step + 1;
  // 2단계를 떠나기 전에 입력 중이던 답변을 저장하고 점검값을 갱신한다.
  // (저장은 0.7초 디바운스라, 그냥 넘어가면 화면 요약이 옛 숫자로 남는다.)
  if (state.step === 2) await flushAnswerEdits();
  setStep(next);
  if (next === 2) await runAnalysis();
  if (next === 3) ensureTerms();
  if (next === 4) prepareExportStep();
});

/* ------------------------------------------------------------------ */
/* 2단계 — 분석                                                        */
/* ------------------------------------------------------------------ */

/**
 * 분석 요청 본문 — 화면이 들고 있는 초안·답변·모드와, 업로드 문서에서 뽑아 둔 그림 토큰.
 * 그림 바이트는 브라우저가 들고 다니지 않는다(서버가 토큰으로 찾는다).
 */
function analyzePayload() {
  return {
    text: state.text,
    answers: state.answers,
    mask: state.mask,
    ai_mode: state.aiMode,
    image_token: state.source?.image_token || undefined,
  };
}

async function runAnalysis({ silent = false } = {}) {
  if (state.text.trim().length < 20) return;
  const list = $("#question-list");
  if (!silent && !state.analysis) list.innerHTML = `<div class="empty-state">초안을 점검하는 중…</div>`;
  try {
    const data = await api("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(analyzePayload()),
    });
    state.analysis = data;
    state.imageSent = Number(data.images?.sent || 0);
    state.imageMessage = data.images?.notice || "";
    renderImageNotice();
    renderSummary(data);
    renderCoverage(data);
    renderQuestions();
    updatePrivacyNote({ masked_count: data.masking?.report?.total || 0 });
  } catch (error) {
    list.innerHTML = `<div class="empty-state">${esc(error.message)}</div>`;
  }
}

/** 비율(0~1)을 화면·문서가 함께 쓰는 정수 % 로 바꾼다. 내보내기 문서도 같은 규칙을 쓴다. */
function pct(ratio) {
  return Math.round((Number(ratio) || 0) * 100);
}

function renderSummary(analysis) {
  const summary = analysis.summary || {};
  const stats = analysis.stats || {};
  const draft = pct(summary.draft_score);
  const effective = pct(summary.effective_score);
  const items = [
    { label: "초안 기준 커버리지", value: `${draft}`, unit: "%", note: "12개 항목 평균" },
    { label: "답변 반영 커버리지", value: `${effective}`, unit: "%", note: effective > draft ? `+${effective - draft}%p 올라감` : "답변을 적으면 올라갑니다" },
    { label: "항목 상태", value: `${summary.covered || 0}`, unit: `/ ${summary.dimensions || 12}`, note: `일부 ${summary.partial || 0} · 비어 있음 ${summary.missing || 0}` },
    { label: "질문 진행", value: `${stats.answered || 0}`, unit: `/ ${stats.total || 0}`, note: `미답변 ${stats.unanswered || 0} · 건너뜀 ${stats.skipped || 0}` },
  ];
  $("#analysis-summary").innerHTML = items.map((item) => `
    <div class="summary-item">
      <div class="label">${esc(item.label)}</div>
      <div class="value">${esc(item.value)}<small>${esc(item.unit)}</small></div>
      <div class="note">${esc(item.note)}</div>
    </div>`).join("");
}

function renderCoverage(analysis) {
  const list = $("#coverage-list");
  const questions = state.analysis?.questions || [];
  list.innerHTML = (analysis.coverage || []).map((row) => {
    const draft = pct(row.draft_ratio);
    const effective = pct(row.effective_ratio);
    const missing = (row.missing || []).map((m) => m.label).join(", ");
    const count = questions.filter((q) => q.dimension === row.key).length;
    const active = state.focusDimension === row.key;
    return `
      <div class="coverage-row ${active ? "is-focused" : ""}" data-dim="${row.key}"
           role="button" tabindex="0" aria-pressed="${active}"
           title="${esc(row.label)} 항목의 질문만 보기">
        <div class="coverage-top">
          <span class="status-dot ${row.status}"></span>
          <span class="coverage-label">${esc(row.label)}</span>
          <span class="coverage-ratio">${draft}%${effective > draft ? ` → <b style="color:var(--teal-dark)">${effective}%</b>` : ""}</span>
        </div>
        <div class="bar">
          <span class="fill" style="width:${draft}%"></span>
          <span class="fill-answer" style="width:${Math.max(effective - draft, 0)}%"></span>
        </div>
        ${missing ? `<div class="coverage-missing">빠진 것: <b>${esc(missing)}</b></div>` : ""}
        <div class="coverage-foot">
          <span class="coverage-count">질문 ${count}개</span>
          <span class="coverage-cue">${active ? "✕ 필터 해제" : "질문 보기 →"}</span>
        </div>
      </div>`;
  }).join("");

  $$(".coverage-row", list).forEach((row) => {
    row.addEventListener("click", () => setFocus(row.dataset.dim));
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        setFocus(row.dataset.dim);
      }
    });
  });
}

/** 왼쪽 '항목별 점검'에서 항목을 눌렀을 때 — 그 항목 질문만 보여 준다. */
function setFocus(dim) {
  state.focusDimension = dim && state.focusDimension !== dim ? dim : null;
  if (state.analysis) renderCoverage(state.analysis);
  renderQuestions();
  if (!state.focusDimension) return;
  const list = $("#question-list");
  list.classList.remove("is-flashing");
  void list.offsetWidth;          // 애니메이션을 다시 시작하려고 레이아웃을 한 번 읽는다
  list.classList.add("is-flashing");
  if (window.matchMedia("(max-width: 1020px)").matches) {
    list.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

/** 지금 항목 필터가 걸려 있으면 질문 목록 위에 '무엇만 보고 있는지'를 띄운다. */
function renderScopeBanner() {
  const box = $("#question-scope");
  if (!box) return;
  if (!state.focusDimension) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const row = (state.analysis?.coverage || []).find((item) => item.key === state.focusDimension);
  const label = row?.label || state.focusDimension;
  box.hidden = false;
  box.innerHTML = `<span><b>${esc(label)}</b> 항목 질문 ${filteredQuestions().length}개만 보고 있습니다.</span>
    <button type="button" class="chip-tab" id="scope-clear">전체 질문 보기</button>`;
  $("#scope-clear").addEventListener("click", () => setFocus(null));
}

/* 원클릭 답변 칩 — 항목마다 실제로 나올 법한 답을 먼저 두고, 공통 칩을 뒤에 붙인다.
   2026-12-09: '사내 문서·폴더 참고'·'구두 인계 예정' 같은 칩이 이 앱이 모호하다고 지적하는
   바로 그 표현이라, 칩을 누른 답이 다시 꼬리질문을 부르는 앞뒤가 맞지 않는 상태였다.
   항목별로 후임자가 실제로 적을 문장을 예시로 제시해, 누른 뒤 조금만 고치면 되게 한다. */
const QUICK_ANSWERS_COMMON = ["해당 없음", "자료 확인 후 기재"];
const QUICK_ANSWERS_BY_DIMENSION = {
  scope: ["정기 업무와 건별 요청으로 나뉩니다", "건별 요청은 하루 2~3건입니다"],
  routine: ["매월 3영업일까지입니다", "주말이면 다음 영업일까지입니다"],
  exception: ["50만원 넘으면 팀장 승인", "반려는 월 3~4건입니다"],
  contacts: ["부재 시 대리에게 연락", "평일 9~17시 통화 가능"],
  systems: ["업무포털 → 계약관리 메뉴", "권한은 팀장 승인 후 3일"],
  rules: ["약관 제12조를 따릅니다", "2026. 4. 1 시행본입니다"],
  pending: ["회신 대기 중입니다", "마감은 12/12입니다"],
  documents: ["공유드라이브 계약 폴더", "최신본은 _v날짜 파일"],
  budget: ["연 4,800만원 용역입니다", "매월 검수 후 정산합니다"],
  reporting: ["팀장 전결 후 부장님 보고", "매주 금요일 15시 보고"],
  verify: ["접수대장과 대조합니다", "오류는 당일 정정 요청"],
  support: ["12/12까지 질문 가능", "이후 파트 동료에게 문의"],
};

/** 카드에 띄울 칩 — 그 항목의 실무 답변 예시 + 공통 칩. */
function quickAnswersFor(question) {
  const specific = QUICK_ANSWERS_BY_DIMENSION[question?.dimension] || [];
  return specific.concat(QUICK_ANSWERS_COMMON);
}
const STATUS_LABELS = { all: "모든 상태", unanswered: "미답변", answered: "답변 완료", skipped: "건너뜀" };

/** 화면의 '핵심 질문' — 초안에 비어 있거나 우선순위가 높은 질문. */
function isCore(question) {
  return question?.priority === "high";
}

function questionStats() {
  const questions = state.analysis?.questions || [];
  const stats = state.analysis?.stats || {};
  const core = questions.filter(isCore);
  const count = (list, status) => list.filter((q) => q.status === status).length;
  return {
    total: stats.total ?? questions.length,
    answered: stats.answered ?? count(questions, "answered"),
    skipped: stats.skipped ?? count(questions, "skipped"),
    unanswered: stats.unanswered ?? count(questions, "unanswered"),
    coreTotal: stats.core_total ?? core.length,
    coreAnswered: stats.core_answered ?? count(core, "answered"),
    coreUnanswered: stats.core_unanswered ?? count(core, "unanswered"),
    coreSkipped: count(core, "skipped"),
  };
}

/** 상단 질문 범위 전환과 진행 현황을 현재 점검 결과에 맞춘다. */
function renderQuestionToolbar() {
  if (!state.analysis) return;
  const stats = questionStats();
  const core = state.questionScope === "core";
  const total = core ? stats.coreTotal : stats.total;
  const answered = core ? stats.coreAnswered : stats.answered;
  const unanswered = core ? stats.coreUnanswered : stats.unanswered;
  const skipped = core ? stats.coreSkipped : stats.skipped;
  const percent = total ? Math.round((answered / total) * 100) : 0;

  $$(".scope-btn").forEach((button) => {
    const active = (button.dataset.scope === "core") === core;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  const countAll = $("#scope-count-all");
  const countCore = $("#scope-count-core");
  if (countAll) countAll.textContent = stats.total;
  if (countCore) countCore.textContent = stats.coreTotal;

  const text = $("#q-progress-text");
  const fill = $("#q-progress-fill");
  const note = $("#q-progress-note");
  if (text) text.innerHTML = `${core ? "핵심 답변" : "답변"} <b>${answered}</b> / ${total} <small>${percent}%</small>`;
  if (fill) fill.style.width = `${percent}%`;
  if (note) note.textContent = total ? `미답변 ${unanswered} · 건너뜀 ${skipped}` : "";
}

/** 지금 범위(전체/핵심) 안에서 상태 탭 개수를 다시 센다. */
function syncStatusTabs() {
  const scoped = (state.analysis?.questions || [])
    .filter((question) => state.questionScope === "all" || isCore(question));
  $$(".chip-tab", $("#question-filter")).forEach((tab) => {
    const filter = tab.dataset.filter;
    tab.classList.toggle("is-active", filter === state.questionFilter);
    const count = scoped.filter((q) => filter === "all" || q.status === filter).length;
    tab.textContent = `${STATUS_LABELS[filter] || filter} ${count}`;
  });
}

function filteredQuestions() {
  const questions = state.analysis?.questions || [];
  return questions.filter((question) => {
    if (state.questionScope === "core" && !isCore(question)) return false;
    if (state.focusDimension && question.dimension !== state.focusDimension) return false;
    if (state.questionFilter === "all") return true;
    return question.status === state.questionFilter;
  });
}

function renderQuestions() {
  const list = $("#question-list");
  if (voice.active) stopVoice();      // 목록을 다시 그리기 전에 듣던 음성 인식을 마무리한다
  const questions = filteredQuestions();
  const allQuestions = state.analysis?.questions || [];

  syncStatusTabs();
  renderQuestionToolbar();
  renderScopeBanner();

  if (!questions.length) {
    let empty = "질문이 없습니다. 초안이 충분히 채워져 있습니다.";
    if (allQuestions.length) {
      empty = state.questionScope === "core" && !state.focusDimension && state.questionFilter === "all"
        ? "핵심 질문이 없습니다. '전체 질문'을 눌러 나머지를 확인해 보세요."
        : "이 조건에 해당하는 질문이 없습니다.";
    }
    list.innerHTML = `<div class="empty-state">${empty}</div>`;
    return;
  }

  list.innerHTML = questions.map((question) => {
    const priority = question.priority === "high" ? "우선" : "보통";
    const statusText = { answered: "답변 완료", skipped: "건너뜀", unanswered: "미답변" }[question.status];
    const collapsed = isCardCollapsed(question);
    const answerText = question.answer || "";
    return `
      <article class="question-card ${question.source === "llm" ? "is-llm" : ""} is-${question.status}${collapsed ? " is-collapsed" : ""}" data-id="${esc(question.id)}">
        <div class="q-head">
          <button type="button" class="q-dim q-dim-btn" data-dim="${esc(question.dimension)}" title="${esc(question.dimension_label)} 항목의 질문만 보기 — 같은 방식으로 누르면 전체로 돌아갑니다">${esc(question.dimension_label)}</button>
          <span class="q-priority ${question.priority === "high" ? "" : "normal"}">${priority}</span>
          ${question.source === "llm" ? `<span class="q-source">AI 추가 질문</span>` : ""}
          ${question.signal ? `<span class="chip weak">${esc(question.signal)}</span>` : ""}
          <span class="q-status ${question.status}">${statusText}</span>
          <button type="button" class="q-toggle" data-act="toggle" aria-expanded="${collapsed ? "false" : "true"}">${collapsed ? "답변 보기" : "접기"}</button>
        </div>
        <div class="q-text" data-act="toggle">${esc(question.question)}</div>
        <div class="q-answer-preview" data-act="toggle"><b>내 답변</b><span>${esc(question.answer || "")}</span></div>
        <div class="q-body">
          <div class="q-why">${esc(question.why || "")}</div>
          ${question.evidence ? `<div class="q-evidence"><b>초안에서</b>${esc(question.evidence)}</div>` : ""}
          <div class="q-chips" role="group" aria-label="이 항목에 자주 쓰는 답을 한 번에 채우기">
            <span class="q-chips-label">빠른 입력</span>
            ${quickAnswersFor(question).map((phrase) => `<button type="button" class="q-chip${answerText.includes(phrase) ? " is-on" : ""}" data-fill="${esc(phrase)}" aria-pressed="${answerText.includes(phrase)}">${esc(phrase)}</button>`).join("")}
          </div>
          <div class="q-answer">
            <textarea rows="2" placeholder="여기에 답을 적으면 초안에 함께 정리됩니다. (입력하면 자동 저장)">${esc(answerText)}</textarea>
            <div class="q-voice">
              <button type="button" class="q-mic" data-mic aria-pressed="false"${MIC_SUPPORTED ? "" : ` disabled title="${esc(micDisabledReason())}"`}>
                <span class="q-mic-icon" aria-hidden="true">🎤</span><span class="q-mic-text">음성 입력</span>
              </button>
              <span class="q-mic-status" role="status" aria-live="polite"></span>
            </div>
          </div>
          <div class="q-actions">
            <button type="button" class="link-btn toggle-skip">${question.status === "skipped" ? "건너뜀 해제" : "건너뜀으로 표시"}</button>
            <span class="saved"></span>
          </div>
          ${question.hint ? `<details class="q-hint-wrap"><summary class="link-btn">예시로 이렇게 적으면 좋아요</summary><div class="q-hint"><span class="q-hint-label">아래는 다른 업무를 가정한 예시 문장입니다. 그대로 쓰지 말고 내 업무에 맞게 바꿔 적어 주세요.</span><span class="q-hint-text">${esc(question.hint)}</span></div></details>` : ""}
        </div>
      </article>`;
  }).join("");

  $$(".question-card", list).forEach((card) => bindQuestionCard(card));
}

/** 답변을 마친 카드는 기본으로 접어 두고, 사용자가 편 것을 기억한다. */
function isCardCollapsed(question) {
  if (question.status !== "answered") return false;
  return !state.openIds.has(question.id);
}

function setCardCollapsed(card, collapsed) {
  const id = card.dataset.id;
  card.classList.toggle("is-collapsed", collapsed);
  if (collapsed) state.openIds.delete(id);
  else state.openIds.add(id);
  const toggle = $(".q-toggle", card);
  if (toggle) {
    toggle.textContent = collapsed ? "답변 보기" : "접기";
    toggle.setAttribute("aria-expanded", String(!collapsed));
  }
  const preview = $(".q-answer-preview span", card);
  const textarea = $("textarea", card);
  if (preview && textarea) preview.textContent = textarea.value.trim();
  if (!collapsed && textarea) autosize(textarea);   // 펼칠 때 내용 높이에 맞춘다
}

function bindQuestionCard(card) {
  const id = card.dataset.id;
  const textarea = $("textarea", card);
  const saved = $(".saved", card);
  const question = (state.analysis?.questions || []).find((q) => q.id === id);

  // 카드 머리·질문 문장·답변 미리보기를 누르면 접기/펼치기. 항목 배지를 누르면 그 항목 질문만.
  card.addEventListener("click", (event) => {
    const dimButton = event.target.closest(".q-dim-btn");
    if (dimButton) {
      setFocus(dimButton.dataset.dim);
      return;
    }
    if (event.target.closest("[data-act='toggle']")) {
      setCardCollapsed(card, !card.classList.contains("is-collapsed"));
    }
  });

  const save = debounce(() => commitAnswer(card, textarea.value, { savedText: "저장됨" }), 700);
  answerSaves.set(id, save);      // 단계 이동·내보내기 직전에 flush 하려고 들고 있는다

  textarea.addEventListener("input", () => {
    state.openIds.add(id);          // 쓰는 동안에는 카드가 접히지 않게 한다
    autosize(textarea);
    setChipState(card, textarea.value.trim());
    save();
  });
  textarea.addEventListener("focus", () => { state.openIds.add(id); });
  autosize(textarea);

  // 원클릭 선택 칩 — 자주 쓰는 답을 한 번에 채운다. 누른 뒤에도 직접 고칠 수 있다.
  $$(".q-chip", card).forEach((chip) => {
    chip.addEventListener("click", (event) => {
      event.stopPropagation();
      applyQuickAnswer(card, chip.dataset.fill);
    });
  });

  // 🎤 음성 입력 — 같은 카드에서 다시 누르면 멈춘다.
  const mic = $(".q-mic", card);
  if (mic) {
    mic.addEventListener("click", (event) => {
      event.stopPropagation();
      if (voice.active) { stopVoice(); return; }
      startVoice(card);
    });
  }

  $(".toggle-skip", card).addEventListener("click", async () => {
    const current = state.answers[id] || { text: "", skipped: false };
    const skipped = !current.skipped;
    state.answers[id] = { text: textarea.value.trim(), skipped };
    if (!state.answers[id].text && !skipped) delete state.answers[id];
    card.classList.toggle("is-skipped", skipped);
    card.classList.toggle("is-answered", !skipped && !!textarea.value.trim());
    const status = $(".q-status", card);
    status.textContent = skipped ? "건너뜀" : (textarea.value.trim() ? "답변 완료" : "미답변");
    status.className = `q-status ${skipped ? "skipped" : textarea.value.trim() ? "answered" : "unanswered"}`;
    $(".toggle-skip", card).textContent = skipped ? "건너뜀 해제" : "건너뜀으로 표시";
    await refreshCoverageOnly();
  });
}

function autosize(el) {
  el.style.height = "auto";
  el.style.height = `${Math.min(Math.max(el.scrollHeight, 54), 260)}px`;
}

/** 카드의 상태 배지·테두리·칩 표시를 점검 결과에 맞춘다(카드를 다시 그리지 않는다). */
function updateCardStatus(card, question) {
  card.classList.remove("is-answered", "is-skipped", "is-unanswered");
  card.classList.add(`is-${question.status}`);
  const status = $(".q-status", card);
  if (status) {
    status.textContent = { answered: "답변 완료", skipped: "건너뜀", unanswered: "미답변" }[question.status];
    status.className = `q-status ${question.status}`;
  }
  const skip = $(".toggle-skip", card);
  if (skip) skip.textContent = question.status === "skipped" ? "건너뜀 해제" : "건너뜀으로 표시";
  setChipState(card, question.answer || "");
}

function setChipState(card, answerText) {
  $$(".q-chip", card).forEach((chip) => {
    const on = String(answerText || "").includes(chip.dataset.fill);
    chip.classList.toggle("is-on", on);
    chip.setAttribute("aria-pressed", String(on));
  });
}

/** 답변을 저장하고 카드 상태·진행률을 바로 갱신한다. */
async function commitAnswer(card, value, { savedText = "저장됨" } = {}) {
  const id = card.dataset.id;
  const question = (state.analysis?.questions || []).find((q) => q.id === id);
  if (!question) return;
  const text = String(value ?? "").trim();
  const previous = state.answers[id] || {};
  const skipped = text ? false : previous.skipped || false;
  if (text || skipped) state.answers[id] = { text, skipped };
  else delete state.answers[id];

  question.answer = text;
  question.skipped = skipped;
  question.status = text ? "answered" : skipped ? "skipped" : "unanswered";
  const preview = $(".q-answer-preview span", card);
  if (preview) preview.textContent = text;
  const saved = $(".saved", card);
  if (saved) {
    saved.textContent = savedText;
    setTimeout(() => { saved.textContent = ""; }, 1400);
  }
  updateCardStatus(card, question);
  await refreshCoverageOnly();
}

/** 칩을 누르면 답을 채운다. 이미 적힌 답은 지우지 않고 뒤에 덧붙인다. */
async function applyQuickAnswer(card, phrase) {
  const textarea = $("textarea", card);
  if (!textarea || !phrase) return;
  const current = textarea.value.trim();
  if (current.includes(phrase)) return;      // 같은 답을 두 번 붙이지 않는다
  const next = current ? `${current} / ${phrase}` : phrase;
  textarea.value = next;
  autosize(textarea);
  state.openIds.add(card.dataset.id);
  await commitAnswer(card, next, { savedText: "채워 넣음" });
}

/* ------------------------------------------------------------------ */
/* 2단계 — 질문 칸별 음성 입력 (Web Speech API)                        */
/* ------------------------------------------------------------------ */

const SpeechRecognitionClass = window.SpeechRecognition || window.webkitSpeechRecognition || null;
const MIC_SUPPORTED = !!SpeechRecognitionClass && window.isSecureContext;

const VOICE_ERRORS = {
  "not-allowed": "마이크 사용이 허용되지 않았습니다. 주소창의 마이크 권한을 '허용'으로 바꾼 뒤 다시 눌러 주세요.",
  "service-not-allowed": "이 브라우저에서는 음성 인식 서비스가 막혀 있습니다. 다른 브라우저에서 시도해 주세요.",
  "audio-capture": "마이크를 찾지 못했습니다. 마이크가 연결되어 있는지 확인해 주세요.",
  "network": "음성 인식 서버에 연결하지 못했습니다. 네트워크를 확인한 뒤 다시 시도해 주세요.",
  "language-not-supported": "이 브라우저는 한국어 음성 인식을 지원하지 않습니다.",
};

/** 음성 입력을 쓸 수 없는 이유(없으면 빈 문자열). */
function micDisabledReason() {
  if (!SpeechRecognitionClass) return "이 브라우저는 음성 인식을 지원하지 않습니다. Chrome·Edge 최신 버전에서 사용할 수 있어요.";
  if (!window.isSecureContext) return "음성 인식은 https 주소에서만 동작합니다. 데모 사이트(https)나 localhost에서 사용해 주세요.";
  return "";
}

function renderMicNote() {
  const note = $("#mic-note");
  if (!note) return;
  const reason = micDisabledReason();
  note.hidden = !reason;
  note.textContent = reason ? `🎤 음성 입력을 쓸 수 없습니다 — ${reason}` : "";
}

const voice = { active: false, recognition: null, card: null, textarea: null, base: "", finalText: "", error: "", timer: null };

function setVoiceButton(card, listening) {
  const button = $(".q-mic", card);
  if (button) {
    button.classList.toggle("is-listening", listening);
    button.setAttribute("aria-pressed", String(listening));
    const label = $(".q-mic-text", button);
    if (label) label.textContent = listening ? "듣는 중… (눌러서 중지)" : "음성 입력";
  }
  const status = $(".q-mic-status", card);
  if (status) status.textContent = listening ? "듣고 있어요. 말씀을 마치면 자동으로 멈춥니다." : "";
}

function stopVoice() {
  if (!voice.active || !voice.recognition) return;
  try { voice.recognition.stop(); } catch (error) { /* 이미 끝난 인식은 무시 */ }
}

function startVoice(card) {
  const reason = micDisabledReason();
  const status = $(".q-mic-status", card);
  if (reason) { if (status) status.textContent = reason; return; }
  const textarea = $("textarea", card);
  if (!textarea) return;

  const recognition = new SpeechRecognitionClass();
  recognition.lang = "ko-KR";
  recognition.interimResults = true;
  recognition.continuous = false;
  recognition.maxAlternatives = 1;

  voice.active = true;
  voice.recognition = recognition;
  voice.card = card;
  voice.textarea = textarea;
  voice.base = textarea.value.trim() ? `${textarea.value.trim()} ` : "";
  voice.finalText = "";
  voice.error = "";

  state.openIds.add(card.dataset.id);
  setCardCollapsed(card, false);
  setVoiceButton(card, true);
  // 인식이 끝나지 않는 브라우저에서도 버튼이 계속 '듣는 중'으로 남지 않게 30초에서 멈춘다.
  clearTimeout(voice.timer);
  voice.timer = setTimeout(() => { if (voice.recognition === recognition) stopVoice(); }, 30000);

  recognition.onresult = (event) => {
    if (voice.recognition !== recognition) return;
    let finalText = "";
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i += 1) {
      const result = event.results[i];
      if (result.isFinal) finalText += result[0].transcript;
      else interim += result[0].transcript;
    }
    if (finalText) voice.finalText += finalText;
    if (textarea.isConnected) {
      textarea.value = `${voice.base}${voice.finalText}${interim}`.trimStart();
      autosize(textarea);
    }
  };

  recognition.onerror = (event) => { voice.error = event.error || "unknown"; };

  recognition.onend = async () => {
    if (voice.recognition !== recognition) return;
    clearTimeout(voice.timer);
    voice.timer = null;
    const target = voice.card;
    const field = voice.textarea;
    const error = voice.error;
    const heard = voice.finalText;
    voice.active = false;
    voice.recognition = null;
    setVoiceButton(target, false);
    const statusEl = $(".q-mic-status", target);

    if (!heard) {
      if (field && field.isConnected) { field.value = voice.base.trim(); autosize(field); }
      if (statusEl) {
        statusEl.textContent = error && error !== "aborted"
          ? (VOICE_ERRORS[error] || "음성 인식을 마치지 못했습니다. 다시 한 번 눌러 주세요.")
          : "음성이 잘 들리지 않았습니다. 다시 한 번 눌러 말해 주세요.";
      }
      return;
    }
    const value = field && field.isConnected ? field.value : `${voice.base}${heard}`;
    if (statusEl) statusEl.textContent = "음성을 글자로 옮겼습니다. 필요하면 고쳐 주세요.";
    await commitAnswer(target, value, { savedText: "음성으로 입력됨" });
  };

  try {
    recognition.start();
  } catch (error) {
    voice.active = false;
    voice.recognition = null;
    clearTimeout(voice.timer);
    voice.timer = null;
    setVoiceButton(card, false);
    if (status) status.textContent = "음성 인식을 시작하지 못했습니다. 잠시 뒤 다시 눌러 주세요.";
  }
}

/** 디바운스 대기 중인 답변을 지금 저장하고, 점검값 갱신까지 기다린다. */
async function flushAnswerEdits() {
  const jobs = [];
  answerSaves.forEach((save) => {
    const job = save.flush();
    if (job) jobs.push(job);
  });
  await Promise.all(jobs);
  return jobs.length;
}

/** 2단계 요약 스트립과 4단계 문서가 같은 점검값을 쓰도록, 내보내기 직전에 한 번 더 계산한다. */
async function refreshAnalysis() {
  if (state.text.trim().length < 20) return null;
  try {
    const data = await api("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(analyzePayload()),
    });
    state.analysis = data;
    renderSummary(data);
    renderCoverage(data);
    return data;
  } catch (error) {
    // 갱신에 실패해도 화면에 마지막으로 보여 준 값(state.analysis)으로 문서를 만든다 — 두 숫자는 여전히 같다.
    return null;
  }
}

async function refreshCoverageOnly() {
  try {
    const data = await api("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(analyzePayload()),
    });
    const previous = state.analysis;
    state.analysis = data;
    renderSummary(data);
    renderCoverage(data);
    // 질문 카드의 상태 배지만 조용히 갱신 (입력 중 포커스를 잃지 않도록 DOM은 유지)
    $$(".question-card").forEach((card) => {
      const question = data.questions.find((q) => q.id === card.dataset.id);
      if (!question) return;
      const status = $(".q-status", card);
      status.textContent = { answered: "답변 완료", skipped: "건너뜀", unanswered: "미답변" }[question.status];
      status.className = `q-status ${question.status}`;
    });
    const filterCount = $$(".chip-tab", $("#question-filter"));
    filterCount.forEach((tab) => {
      const filter = tab.dataset.filter;
      const count = data.questions
        .filter((q) => state.questionScope === "all" || isCore(q))
        .filter((q) => filter === "all" || q.status === filter).length;
      tab.textContent = `${STATUS_LABELS[filter] || filter} ${count}`;
    });
    renderQuestionToolbar();
    if (previous && previous.stats.unanswered !== data.stats.unanswered) {
      $("#step-hint").textContent = `미답변 질문 ${data.stats.unanswered}개 · 답변하면 커버리지가 올라갑니다.`;
    }
  } catch (error) {
    /* 조용히 무시: 입력 자체는 막지 않는다 */
  }
}

$$(".chip-tab", $("#question-filter")).forEach((tab) => {
  tab.addEventListener("click", () => {
    state.questionFilter = tab.dataset.filter;
    renderQuestions();
  });
});

$$(".scope-btn").forEach((button) => {
  button.addEventListener("click", () => {
    state.questionScope = button.dataset.scope === "core" ? "core" : "all";
    renderQuestions();
  });
});

/* ------------------------------------------------------------------ */
/* 3단계 — 약관 매칭                                                    */
/* ------------------------------------------------------------------ */

async function loadRegulations() {
  try {
    const data = await api("/api/regulations");
    state.regulations = data.items;
    renderRegulationOptions();
    renderRegMeta();
  } catch (error) {
    toast(error.message);
  }
}

function renderRegulationOptions() {
  const select = $("#regulation-select");
  if (!select) return;
  const items = state.regulations || [];
  if (!items.some((item) => item.id === state.regulationId)) {
    state.regulationId = items[0]?.id || "kepco";
  }
  select.innerHTML = items.map((item) => `
    <option value="${esc(item.id)}" ${item.id === state.regulationId ? "selected" : ""}>
      ${esc(item.name)}${item.version_label ? ` (${esc(item.version_label)})` : ""} · 조문 ${item.article_count}개
    </option>`).join("");
}

/* 3단계의 두 경로: 사내 표준약관 AI 연결 / 규정 파일 업로드 */

function setTermsStatus(kind, text) {
  const badge = $("#terms-status");
  if (!badge) return;
  badge.className = `ai-status is-${kind}`;
  $("#terms-status-text").textContent = text;
}

function setMatchEmpty(text) {
  const list = $("#match-list");
  if (list && !list.querySelector(".match-card")) {
    list.innerHTML = `<div class="empty-state">${esc(text)}</div>`;
  }
}

function syncTermsSourceControls() {
  $$('input[name="terms-source"]').forEach((input) => { input.checked = input.value === state.termsSource; });
  $$("#terms-source .ai-option").forEach((label) => {
    label.classList.toggle("is-selected", label.querySelector("input")?.value === state.termsSource);
  });
  $("#terms-pdf-panel").hidden = state.termsSource !== "pdf";
  $("#terms-internal-panel").hidden = state.termsSource !== "internal";
}

function renderTermsSourceDetail() {
  const box = $("#terms-source-detail");
  if (!box) return;
  if (state.termsSource === "internal") {
    const endpoint = state.termsCheck?.endpoint || state.termsInternal?.endpoint || "";
    box.innerHTML = `<b>사내 표준약관 AI가 초안 문장마다 조문을 찾아 줍니다.</b>`
      + `<span>사내망 안에서만 처리됩니다.</span>`
      + (endpoint
        ? `<span title="${esc(endpoint)}">· ${esc(endpoint)}</span>`
        : `<span>· 주소 미설정</span>`);
    return;
  }
  box.innerHTML = `<b>올린 규정·매뉴얼 파일(또는 내장 샘플)에서 조문을 직접 찾습니다.</b>`
    + `<span>파일은 지금 세션에서만 쓰이고 저장되지 않습니다.</span>`;
}

function setTermsSource(source, { check = true } = {}) {
  if (!["pdf", "internal"].includes(source)) return;
  state.termsSource = source;
  state.terms = null;
  $("#match-list").innerHTML = "";
  $("#terms-summary").innerHTML = "";
  syncTermsSourceControls();
  renderTermsSourceDetail();
  renderTermsNotice(null);
  renderRegMeta();
  if (source === "internal") {
    setTermsStatus("check", "연결 확인 중…");
    if (check) runTermsCheck();
    return;
  }
  setTermsStatus("off", "규정·매뉴얼 파일 · 바로 사용");
}

async function loadTermsStatus() {
  const data = await api("/api/terms/status");
  state.termsInternal = data.internal || {};
  if (data.pdf?.items?.length) {
    state.regulations = data.pdf.items;
    renderRegulationOptions();
  }
  return data;
}

let termsCheckToken = 0;

async function runTermsCheck(endpoint) {
  const token = ++termsCheckToken;
  setTermsStatus("check", "연결 확인 중…");
  try {
    const data = await api("/api/terms/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: endpoint || undefined }),
    });
    if (token !== termsCheckToken) return;
    state.termsCheck = data;
    if (data.ok) {
      setTermsStatus("on", "연결됨");
      renderTermsNotice(null);
      toast(data.message || "사내 표준약관 AI 연결을 확인했습니다");
      if (state.text.trim()) runMatch();
    } else {
      setTermsStatus("fail", "연결 안 됨");
      renderTermsNotice(data);
      setMatchEmpty("사내 표준약관 AI 연결을 확인하면 조항을 찾습니다. 위 카드에서 주소를 넣거나 '규정 파일 업로드로 진행하기'를 눌러 주세요.");
    }
  } catch (error) {
    if (token !== termsCheckToken) return;
    state.termsCheck = { ok: false, status: "error", message: "연동할 수 있는 사내 표준약관 AI를 찾지 못하였어요.", reason: error.message };
    setTermsStatus("fail", "연결 안 됨");
    renderTermsNotice(state.termsCheck);
    setMatchEmpty("사내 표준약관 AI 연결을 확인하면 조항을 찾습니다. 위 카드에서 주소를 넣거나 '규정 파일 업로드로 진행하기'를 눌러 주세요.");
  }
  renderTermsSourceDetail();
  renderRegMeta();
}

function renderTermsNotice(data) {
  const box = $("#terms-notice");
  if (!box) return;
  if (!data) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const showEndpoint = state.termsEndpointOpen || !!state.termsEndpoint;
  box.hidden = false;
  box.innerHTML = `
    <div class="ai-notice" role="status">
      <div class="ai-notice-head">
        <span class="ai-notice-mark">!</span>
        <div>
          <strong>${esc(data.message || "연동할 수 있는 사내 표준약관 AI를 찾지 못하였어요.")}</strong>
          ${data.reason ? `<p class="muted small">${esc(data.reason)}</p>` : ""}
        </div>
      </div>
      <div class="ai-notice-actions">
        <button type="button" class="btn ghost" data-terms-action="retry">사내 표준약관 AI 다시 연결하기</button>
        <button type="button" class="btn" data-terms-action="pdf">규정 파일 업로드로 진행하기</button>
      </div>
      <div class="ai-endpoint-row" ${showEndpoint ? "" : "hidden"}>
        <label class="field-label" for="terms-endpoint">사내 표준약관 AI 주소</label>
        <div class="endpoint-line">
          <input id="terms-endpoint" type="text" inputmode="url" placeholder="https://terms.internal/api/search" value="${esc(state.termsEndpoint)}" />
          <button type="button" class="btn ghost" data-terms-action="test">연결 확인</button>
        </div>
        <p class="muted small">관리자에게 받은 조항 검색 API 주소를 넣고 연결을 확인하세요. 주소를 모르면 '규정 파일 업로드로 진행하기'를 누르면 됩니다.</p>
      </div>
    </div>`;

  const input = $("#terms-endpoint");
  if (input) {
    input.addEventListener("input", () => { state.termsEndpoint = input.value; });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        runTermsCheck(input.value.trim());
      }
    });
  }
}

$("#terms-notice").addEventListener("click", (event) => {
  const button = event.target.closest("[data-terms-action]");
  if (!button) return;
  const action = button.dataset.termsAction;
  const input = $("#terms-endpoint");

  if (action === "pdf") {
    state.termsEndpointOpen = false;
    setTermsSource("pdf");
    if (state.text.trim()) runMatch();
    toast("규정 파일로 조항을 찾습니다");
    return;
  }
  if (action === "retry") {
    // 주소 입력이 닫혀 있으면 먼저 열고 포커스를 준다. 다시 누르면 그 주소로 재시도한다.
    if (input && !state.termsEndpointOpen && !state.termsEndpoint) {
      state.termsEndpointOpen = true;
      renderTermsNotice(state.termsCheck || { message: "연동할 수 있는 사내 표준약관 AI를 찾지 못하였어요.", reason: "" });
      $("#terms-endpoint")?.focus();
      return;
    }
    runTermsCheck(input ? input.value.trim() : undefined);
    return;
  }
  if (action === "test") runTermsCheck(input ? input.value.trim() : undefined);
});

$$('input[name="terms-source"]').forEach((input) => {
  input.addEventListener("change", () => {
    state.termsEndpointOpen = false;
    setTermsSource(input.value);
    if (input.value === "pdf" && state.text.trim()) runMatch();
  });
});

$("#terms-mask").addEventListener("change", (event) => {
  state.termsMask = event.target.checked;
  if (state.text.trim()) runMatch();
});

$("#btn-terms-to-pdf").addEventListener("click", () => {
  state.termsEndpointOpen = false;
  setTermsSource("pdf");
  renderRegMeta();
  if (state.text.trim()) runMatch();
  toast("규정 파일로 조항을 찾습니다");
});

/* 규정·매뉴얼이 없는 회사는 이 단계를 건너뛰고 바로 내보낸다. */
$("#btn-skip-terms").addEventListener("click", () => {
  setStep(4);
  prepareExportStep();
  // 건너뛰었으니 근거 검토 결과는 빼고 내보낸다. 필요하면 4단계에서 다시 켤 수 있다.
  $("#include-terms").checked = false;
});

function currentRegulation() {
  return state.regulations.find((item) => item.id === state.regulationId) || null;
}

function renderRegMeta() {
  const box = $("#reg-meta");
  if (!box) return;
  if (state.termsSource === "internal") {
    const endpoint = state.termsCheck?.endpoint || state.termsInternal?.endpoint || "";
    const connected = !!state.termsCheck?.ok;
    box.innerHTML = `
      <span class="kv">경로 <b>사내 표준약관 AI</b></span>
      <span class="kv">상태 <b>${connected ? "연결됨" : "연결 확인 필요"}</b></span>
      ${endpoint ? `<span class="kv" title="${esc(endpoint)}">주소 <b>${esc(endpoint)}</b></span>` : `<span class="kv">주소 <b>설정 안 됨</b></span>`}
      <span class="kv">보내는 곳 <b>사내망</b></span>`;
    return;
  }
  const reg = currentRegulation();
  if (!reg) return;
  box.innerHTML = `
    <span class="kv">문서 <b>${esc(reg.filename || reg.name)}</b></span>
    <span class="kv">쪽수 <b>${reg.page_count}</b></span>
    <span class="kv">조문 <b>${reg.article_count}</b>개 / 검색단위 <b>${reg.unit_count}</b></span>
    ${reg.version_label ? `<span class="kv">시행 <b>${esc(reg.version_label)}</b></span>` : ""}
    ${reg.id === "kepco" ? `<a class="kv" href="/api/samples/regulation/kepco">원문 PDF 내려받기</a>` : ""}`;
}

$("#regulation-select").addEventListener("change", (event) => {
  state.regulationId = event.target.value;
  state.terms = null;
  renderRegMeta();
  $("#match-list").innerHTML = "";
  $("#terms-summary").innerHTML = "";
});

async function ensureTerms() {
  if (!state.termsSourceReady) {
    try {
      await loadTermsStatus();
    } catch (error) {
      toast(error.message);
    }
    state.termsSourceReady = true;
    // 사내 표준약관 AI 주소가 설정된 환경이면 그쪽을 먼저 시도하고, 없으면 PDF 경로로 바로 진행한다.
    if (state.termsInternal?.configured) {
      setTermsSource("internal", { check: false });
      await runTermsCheck();
      return;
    }
    setTermsSource("pdf", { check: false });
  }
  if (!state.terms) runMatch();
}

$("#btn-match").addEventListener("click", () => runMatch());
$("#btn-match-internal").addEventListener("click", () => runMatch());

async function runMatch() {
  if (state.termsSource === "internal") return runInternalMatch();
  const list = $("#match-list");
  list.innerHTML = `<div class="empty-state">조항을 찾는 중…</div>`;
  try {
    const data = await api("/api/terms", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: state.text, source: "pdf", regulation_id: state.regulationId }),
    });
    state.terms = data;
    renderTerms(data);
  } catch (error) {
    list.innerHTML = `<div class="empty-state">${esc(error.message)}</div>`;
  }
}

async function runInternalMatch() {
  const list = $("#match-list");
  if (!state.termsCheck) {
    await runTermsCheck();
    return;
  }
  if (!state.termsCheck.ok) {
    renderTermsNotice(state.termsCheck);
    list.innerHTML = `<div class="empty-state">사내 표준약관 AI 연결을 확인하면 조항을 찾습니다. 위 카드에서 주소를 넣거나 '규정 파일 업로드로 진행하기'를 눌러 주세요.</div>`;
    return;
  }
  list.innerHTML = `<div class="empty-state">사내 표준약관 AI로 조항을 찾는 중…</div>`;
  try {
    const response = await fetch("/api/terms", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: state.text, source: "internal", mask: state.termsMask }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `요청 실패 (${response.status})`);
    if (data.ok === false) {
      state.termsCheck = data;
      setTermsStatus("fail", "연결 안 됨");
      renderTermsNotice(data);
      renderRegMeta();
      list.innerHTML = `<div class="empty-state">사내 표준약관 AI에서 조항을 받지 못했습니다. 위 카드에서 다시 연결하거나 규정 파일로 진행해 주세요.</div>`;
      return;
    }
    state.terms = data;
    renderTerms(data);
  } catch (error) {
    list.innerHTML = `<div class="empty-state">${esc(error.message)}</div>`;
  }
}

function renderTerms(data) {
  const isInternal = data.source === "internal";
  const stats = data.stats || {};
  const matched = stats.matched || 0;
  const total = stats.sentences || 0;
  const whereNote = isInternal ? "사내 AI가 색인한 원문 기준" : "조문 번호·쪽수는 원문 PDF 기준";
  $("#terms-summary").innerHTML = `
    <div class="summary-item">
      <div class="label">근거 후보를 찾은 문장</div>
      <div class="value">${matched}<small>/ ${total}</small></div>
      <div class="note">나머지는 규정과 직접 관련 없는 업무 문장입니다</div>
    </div>
    <div class="summary-item">
      <div class="label">걸린 조문</div>
      <div class="value">${stats.articles || 0}<small>개</small></div>
      <div class="note">${esc(whereNote)}</div>
    </div>
    <div class="summary-item">
      <div class="label">신뢰도 높음</div>
      <div class="value">${(data.matches || []).filter((m) => m.confidence === "높음").length}<small>건</small></div>
      <div class="note">낮은 후보는 직접 확인이 필요합니다</div>
    </div>
    <div class="summary-item">
      <div class="label">가져온 곳</div>
      <div class="value" style="font-size:19px">${esc(isInternal ? "사내 표준약관 AI" : "규정·매뉴얼 파일")}</div>
      <div class="note">${esc(isInternal ? (data.ai?.masked ? "개인정보를 가린 사본을 보냈습니다" : "사내망 안에서만 처리했습니다") : "올린 파일·내장 샘플에서 직접 찾았습니다")}</div>
    </div>`;

  const list = $("#match-list");
  const notices = (data.notices || []).map((note) => `<div class="terms-note">${esc(note)}</div>`).join("");
  if (!data.matches?.length) {
    list.innerHTML = notices + `<div class="empty-state">${isInternal
      ? "사내 표준약관 AI가 이 초안에서 근거 후보를 찾지 못했습니다. 질문 범위를 좁히거나 규정 파일로 한 번 더 확인해 보세요."
      : "초안에서 약관과 연결되는 문장을 찾지 못했습니다. 규정 파일을 바꾸거나 초안에 근거 규정을 함께 적어 보세요."}</div>`;
    return;
  }

  list.innerHTML = notices + data.matches.map((match) => {
    const primary = match.primary;
    const pageLabel = [primary.paragraph, primary.printed_page !== "" && primary.printed_page != null ? `${primary.printed_page}쪽` : ""]
      .filter(Boolean).join(" ");
    const alternatives = (match.alternatives || []).map((alt) => `
      <div class="alt-row" data-full="${esc(alt.text)}">
        <span class="article-no" style="font-size:13px">${esc(alt.article_no)}</span>
        <span class="article-title" style="font-size:13px">${esc(alt.title)}</span>
        <span class="loc">${alt.printed_page !== "" && alt.printed_page != null ? `${esc(alt.printed_page)}쪽` : esc(alt.location || "")}</span>
        <span class="conf ${esc(alt.confidence)}">${esc(alt.confidence)}</span>
        ${alt.score !== "" && alt.score != null ? `<span class="muted small">점수 ${esc(alt.score)}</span>` : ""}
      </div>`).join("");

    return `
      <article class="match-card">
        <div class="match-sentence"><span class="mark">초안</span><span>${esc(match.sentence)}</span></div>
        <div class="match-body">
          <div class="match-primary">
            <span class="article-no">${esc(primary.article_no)}</span>
            <span class="article-title">${esc(primary.title)}</span>
            ${pageLabel ? `<span class="loc">${esc(pageLabel)}</span>` : (primary.location ? `<span class="loc">${esc(primary.location)}</span>` : "")}
            ${primary.chapter ? `<span class="loc">${esc(primary.chapter)}</span>` : ""}
            <span class="conf ${esc(primary.confidence)}">신뢰도 ${esc(primary.confidence)}</span>
          </div>
          ${primary.reason ? `<div class="match-reason"><b>왜 이 조문인가</b>${esc(primary.reason)}</div>` : ""}
          <div class="excerpt">${highlight(primary.excerpt, primary.matched_terms, primary.matched_words)}</div>
          ${((primary.matched_terms || []).length || (primary.matched_words || []).length) ? `
            <div class="terms-chips">
              ${(primary.matched_terms || []).map((t) => `<span class="chip">${esc(t)}</span>`).join("")}
              ${(primary.matched_words || []).filter((w) => !(primary.matched_terms || []).includes(w)).slice(0, 4).map((w) => `<span class="chip weak">${esc(w)}</span>`).join("")}
            </div>` : ""}
          ${alternatives ? `<div class="alts"><div class="alts-title">다른 후보 조문</div>${alternatives}</div>` : ""}
          ${primary.text ? `<details><summary class="link-btn" style="margin-top:10px">조문 원문 보기</summary>
            <div class="full-text">${esc(primary.text)}</div>
          </details>` : ""}
        </div>
      </article>`;
  }).join("");

  $$(".alt-row", list).forEach((row) => {
    row.addEventListener("click", () => {
      const details = row.closest(".match-body").querySelector(".full-text");
      if (details) details.textContent = row.dataset.full || "";
    });
  });
}

function highlight(text, terms = [], words = []) {
  let html = esc(text);
  const needles = [...terms, ...words].filter(Boolean).sort((a, b) => b.length - a.length);
  needles.forEach((needle) => {
    const safe = esc(needle);
    if (!safe) return;
    html = html.split(safe).join(`<mark>${safe}</mark>`);
  });
  return html;
}

/* 규정 업로드 */
$("#btn-upload-reg").addEventListener("click", () => $("#reg-input").click());
$("#reg-input").addEventListener("change", async () => {
  const file = $("#reg-input").files?.[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  toast("규정 파일을 읽는 중…");
  try {
    const data = await api("/api/regulations", { method: "POST", body: form });
    await loadRegulations();
    state.regulationId = data.regulation.id;
    renderRegulationOptions();
    if (state.termsSource !== "pdf") setTermsSource("pdf", { check: false });
    renderRegMeta();
    toast(`규정을 불러왔습니다 · ${data.regulation.article_count}개 조문`);
    runMatch();
  } catch (error) {
    toast(error.message);
  }
});

/* ------------------------------------------------------------------ */
/* 4단계 — 내보내기                                                    */
/* ------------------------------------------------------------------ */

function prepareExportStep() {
  const pending = (state.analysis?.questions || []).filter((q) => q.status === "unanswered");
  const box = $("#open-questions");
  if (state.terms) $("#include-terms").checked = true;
  if (pending.length) {
    box.innerHTML = `<div class="box"><b>아직 답하지 못한 질문 ${pending.length}개</b><br>
      이 질문들은 문서 마지막에 '아직 답하지 못한 질문 목록'으로 들어갑니다.
      <button class="link-btn" id="back-to-questions">2단계로 돌아가 답하기</button></div>`;
    $("#back-to-questions").addEventListener("click", () => setStep(2));
  } else if (state.analysis) {
    box.innerHTML = `<div class="box" style="background:var(--green-soft);color:#0b5a3d"><b>미답변 질문이 없습니다.</b><br>바로 문서를 생성할 수 있습니다.</div>`;
  } else {
    box.innerHTML = "";
  }

  const imageCount = sourceImageCount();
  if (imageCount > 0) {
    const note = state.imageNote.trim();
    box.innerHTML += `<div class="box" style="margin-top:8px"><b>그림 ${imageCount}장 감지됨</b><br>${
      note
        ? "그림 속 내용 보완이 문서에 함께 들어갑니다."
        : "그림 속 표기·글자는 아직 비어 있습니다. 2단계에서 간단히 적어 두면 문서에 함께 들어갑니다."
    } <button class="link-btn" id="back-to-images">2단계로 돌아가 적기</button></div>`;
    $("#back-to-images").addEventListener("click", () => setStep(2));
  }
}

$("#btn-export").addEventListener("click", async () => {
  // 입력 중이던 답변을 먼저 저장하고, 그 답변으로 요약·문서 숫자를 다시 계산한다.
  // 이렇게 해야 2단계 상단 요약과 문서의 완성도 숫자가 항상 같은 값이 된다.
  await flushAnswerEdits();
  await refreshAnalysis();
  const meta = {
    author: $("#meta-author").value,
    successor: $("#meta-successor").value,
    team: $("#meta-team").value,
    period: $("#meta-period").value,
    base: state.source?.filename || "직접 입력",
  };
  const body = {
    meta,
    text: state.text,
    analysis: state.analysis || {},
    terms: ($("#include-terms").checked && state.terms) ? state.terms : null,
    image_note: state.imageNote.trim(),
    image_count: sourceImageCount(),
  };
  try {
    const data = await api("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    state.exportDoc = data;
    $("#export-preview").innerHTML = mdToHtml(data.markdown);
    $("#export-hint").textContent = `${data.filename}.md · ${data.markdown.length.toLocaleString()}자`;
    ["#btn-download-md", "#btn-download-txt", "#btn-copy"].forEach((sel) => { $(sel).disabled = false; });
    toast("문서를 생성했습니다");
  } catch (error) {
    toast(error.message);
  }
});

function download(name, content, type) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

$("#btn-download-md").addEventListener("click", () => {
  if (!state.exportDoc) return;
  download(`${state.exportDoc.filename}.md`, state.exportDoc.markdown, "text/markdown;charset=utf-8");
});
$("#btn-download-txt").addEventListener("click", () => {
  if (!state.exportDoc) return;
  download(`${state.exportDoc.filename}.txt`, state.exportDoc.text, "text/plain;charset=utf-8");
});
$("#btn-copy").addEventListener("click", async () => {
  if (!state.exportDoc) return;
  try {
    await navigator.clipboard.writeText(state.exportDoc.markdown);
    toast("클립보드에 복사했습니다");
  } catch {
    toast("복사가 차단되었습니다. 다운로드를 이용해 주세요.");
  }
});

/* 아주 작은 마크다운 렌더러 (미리보기용) */
function mdToHtml(markdown) {
  const lines = esc(markdown).split("\n");
  const out = [];
  let inCode = false;
  let listOpen = false;
  let tableBuffer = [];

  const flushList = () => { if (listOpen) { out.push("</ul>"); listOpen = false; } };
  // 표 칸 안의 줄바꿈은 <br>로 살린다(내보내기 문서의 표 칸 줄나눔)
  const cellHtml = (cell) => cell.replace(/&lt;br\s*\/?&gt;/gi, "<br>");
  const flushTable = () => {
    if (!tableBuffer.length) return;
    const rows = tableBuffer.map((row) => row.split("|").slice(1, -1).map((cell) => cell.trim()));
    const isDivider = rows.length && rows.every((cells) => cells.every((cell) => /^:?-{2,}:?$/.test(cell)));
    if (isDivider) { tableBuffer = []; return; }
    const head = rows[0] || [];
    const body = rows.slice(1).filter((cells) => !cells.every((cell) => /^:?-{2,}:?$/.test(cell)));
    out.push("<table><thead><tr>" + head.map((cell) => `<th>${cellHtml(cell)}</th>`).join("") + "</tr></thead><tbody>");
    body.forEach((cells) => out.push("<tr>" + cells.map((cell) => `<td>${cellHtml(cell)}</td>`).join("") + "</tr>"));
    out.push("</tbody></table>");
    tableBuffer = [];
  };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      flushList(); flushTable();
      out.push(inCode ? "</pre>" : "<pre>");
      inCode = !inCode;
      continue;
    }
    if (inCode) { out.push(line); continue; }
    if (line.startsWith("|")) { flushList(); tableBuffer.push(line); continue; }
    flushTable();
    if (!line.trim()) { flushList(); out.push(""); continue; }
    if (line.startsWith("### ")) { flushList(); out.push(`<h3>${line.slice(4)}</h3>`); continue; }
    if (line.startsWith("## ")) { flushList(); out.push(`<h2>${line.slice(3)}</h2>`); continue; }
    if (line.startsWith("# ")) { flushList(); out.push(`<h1>${line.slice(2)}</h1>`); continue; }
    if (line.startsWith("> ")) { flushList(); out.push(`<blockquote>${line.slice(2)}</blockquote>`); continue; }
    if (line.startsWith("---")) { flushList(); out.push("<hr />"); continue; }
    const bullet = line.match(/^(\s*)[-•]\s+(.*)$/);
    if (bullet) {
      if (!listOpen) { out.push("<ul>"); listOpen = true; }
      out.push(`<li>${bullet[2]}</li>`);
      continue;
    }
    flushList();
    out.push(`<p>${line}</p>`);
  }
  flushList(); flushTable();
  if (inCode) out.push("</pre>");
  return out.join("\n").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
}

/* ------------------------------------------------------------------ */
/* 초기화                                                              */
/* ------------------------------------------------------------------ */

(async function init() {
  const mode = currentMode();
  if (mode.key) state.aiMode = mode.key;
  syncModeControls();
  renderAiDetail();
  updateModeBadge();
  syncMaskLock();
  updatePrivacyNote(null);
  renderImageNotice();
  renderMicNote();
  await loadRegulations();
  setStep(1);
  runAiCheck();
})();
