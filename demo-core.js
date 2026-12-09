/* 인수인계서 AI — 정적 시연용 핵심 로직
 *
 * Flask 서버(app/gap.py · app/terms.py · app/export.py · app/masking.py)가 하던 계산을
 * 브라우저에서 같은 결과로 돌리기 위해 옮긴 모듈이다. 화면(app.js)은 서버 API 를 그대로
 * 부르고, demo-api.js 가 그 호출을 이 모듈로 연결한다. 그래서 화면 코드는 손대지 않는다.
 *
 * 옮길 때 지킨 것
 * - 규칙·가중치·문턱값을 원본 그대로 둔다(값을 바꾸면 서버 버전과 결과가 갈라진다).
 * - 숨은 판단을 새로 넣지 않는다. 정적 데모에서 안 되는 것(PDF·한글 5.0 파일 읽기,
 *   사내 AI 연결)만 "안 된다"고 정직하게 돌려준다.
 */
(function (global) {
  'use strict';

  const CORE = {};

  /* ================================================================== */
  /* 공통 유틸                                                          */
  /* ================================================================== */

  const reCache = new Map();

  function compile(pattern, flags) {
    const key = (flags || '') + '\u0000' + pattern;
    if (reCache.has(key)) return reCache.get(key);
    let rx = null;
    try {
      rx = new RegExp(pattern, flags || '');
    } catch (error) {
      rx = null;                       // 지원하지 않는 정규식(아주 오래된 브라우저)은 건너뛴다
    }
    reCache.set(key, rx);
    return rx;
  }

  function test(pattern, text, flags) {
    const rx = compile(pattern, flags);
    return rx ? rx.test(text) : false;
  }

  function firstMatch(pattern, text, flags) {
    const rx = compile(pattern, flags);
    if (!rx) return '';
    const found = rx.exec(text);
    return found ? found[0] : '';
  }

  /** Python round() 와 같게(짝수 반올림) 맞춘다. 비율·점수 표기가 서버와 어긋나지 않도록. */
  function pyRound(value, digits) {
    const d = digits || 0;
    const factor = Math.pow(10, d);
    const scaled = value * factor;
    const floor = Math.floor(scaled);
    const diff = scaled - floor;
    let rounded;
    if (diff > 0.5) rounded = floor + 1;
    else if (diff < 0.5) rounded = floor;
    else rounded = floor % 2 === 0 ? floor : floor + 1;
    return rounded / factor;
  }

  function stripChars(text, chars) {
    const set = chars.replace(/[\\\]^-]/g, '\\$&');
    return String(text).replace(new RegExp('^[' + set + ']+|[' + set + ']+$', 'g'), '');
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/&/g, '&amp;')
      .replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  CORE.pyRound = pyRound;
  CORE.escapeHtml = escapeHtml;

  /* ================================================================== */
  /* 1) 개인정보 가림 (app/masking.py)                                  */
  /* ================================================================== */

  //: 순서가 중요하다. 주민번호·카드·사업자번호를 전화/계좌보다 먼저 처리한다.
  const MASK_PATTERNS = [
    ['rrn', '주민등록번호', '\\b\\d{6}\\s*[-–]\\s*\\d{7}\\b'],
    ['card', '카드번호', '\\b(?:\\d{4}[-\\s]){3}\\d{4}\\b'],
    ['bizno', '사업자등록번호', '\\b\\d{3}-\\d{2}-\\d{5}\\b'],
    ['email', '이메일', '[\\w.+-]+@[\\w-]+\\.[\\w.-]+'],
    ['mobile', '휴대전화', '\\b01[016789][-.\\s]?\\d{3,4}[-.\\s]?\\d{4}\\b'],
    ['tel', '일반전화', '\\b0\\d{1,2}[-.\\s]\\d{3,4}[-.\\s]\\d{4}\\b'],
    ['account', '계좌번호', '\\b\\d{2,6}-\\d{2,6}-\\d{4,8}\\b'],
  ];

  function placeholder(label) {
    return '[가림:' + label + ']';
  }

  function contextAround(text, start, end, label, width) {
    const w = width || 22;
    const left = text.slice(Math.max(0, start - w), start).replace(/\n/g, ' ');
    const right = text.slice(end, end + w).replace(/\n/g, ' ');
    return ('…' + left + placeholder(label) + right + '…').trim();
  }

  CORE.maskText = function maskText(input) {
    const source = input == null ? '' : String(input);
    let masked = source;
    const findings = [];
    MASK_PATTERNS.forEach(([key, label, pattern]) => {
      const rx = compile(pattern, 'g');
      if (!rx) return;
      let count = 0;
      const contexts = [];
      const before = masked;
      masked = before.replace(rx, (match, offset) => {
        count += 1;
        if (contexts.length < 3) {
          contexts.push(contextAround(before, offset, offset + match.length, label));
        }
        return placeholder(label);
      });
      if (count) findings.push({ key, label, count, contexts });
    });
    const total = findings.reduce((sum, finding) => sum + finding.count, 0);
    return {
      text: masked,
      findings,
      total,
      types: findings.map((finding) => finding.label),
    };
  };

  CORE.maskReport = function maskReport(result) {
    return {
      total: result.total,
      findings: result.findings,
      summary: result.findings.map((f) => f.label + ' ' + f.count + '건').join(', ') || '가린 항목 없음',
    };
  };

  /* ================================================================== */
  /* 2) 빈틈 점검 (app/gap.py + app/checklist.py)                       */
  /* ================================================================== */

  const META_LINE_RE = '^-?\\s*(인계자|인수자|소속|부서\\s*/\\s*직무|직무|작성일|인수인계\\s*기간|파일명)\\s*[:：]';
  const MAX_RULE_QUESTIONS = 16;
  /* 문장 단위 되묻기는 빈틈 질문 자리와 별도로 최대 이만큼 더한다(app/gap.py 와 같다). */
  const MAX_VAGUE_QUESTIONS = 4;

  //: 모호한 문장을 어느 항목으로 되물을지 정할 때 쓰는 힌트 (gap.GUESS_HINTS)
  const GUESS_HINTS = [
    ['진행|현안|미결|계류', 'pending'],
    ['폴더|드라이브|경로|최신|버전', 'documents'],
    ['권한|시스템|계정|비밀번호', 'systems'],
    ['예산|계약|정산|지급', 'budget'],
    ['연락처|전화|메일|문의', 'contacts'],
    ['규정|약관|조항|법령', 'rules'],
  ];

  function contentLines(text) {
    const lines = [];
    String(text || '').split('\n').forEach((raw) => {
      const line = raw.trim();
      if (!line) return;
      if (line.startsWith('#')) return;
      if (line.toUpperCase().startsWith('TODO')) return;
      if (test('^\\(작성', line)) return;
      if (test(META_LINE_RE, line)) return;
      // 결재란·서명란 같은 서식 행은 내용이 아니라고 보고 점검에서도 덜어 낸다(내보내기와 같은 판단).
      if (isTableRow(line) && isFormRow(cells(line))) return;
      lines.push(line);
    });
    return lines;
  }

  /** 이 줄이 '알맹이 없는' 줄인가. 모호 표현이 걸려도 기준·양식·명단이 같은 자리에
   *  적혀 있으면(가드) 알맹이가 있는 줄로 본다(app/gap.py 와 같다). */
  function isVague(line, vaguePatterns, guards) {
    return vaguePatterns.some(([pattern]) => {
      const rx = compile(pattern, 'i');
      if (!rx) return false;
      const found = rx.exec(line);
      if (!found) return false;
      return !vagueAnswered(pattern, found[0], line, found.index, guards);
    });
  }

  function signalEvidence(lines, patterns) {
    for (const line of lines) {
      if (patterns.some((pattern) => firstMatch(pattern, line, 'i'))) return line.slice(0, 160);
    }
    return '';
  }

  function normalizeAnswers(answers) {
    const result = {};
    Object.keys(answers || {}).forEach((key) => {
      const value = answers[key];
      let text = '';
      let skipped = false;
      if (value && typeof value === 'object') {
        text = String(value.text || '').trim();
        skipped = !!value.skipped;
      } else {
        text = String(value == null ? '' : value).trim();
      }
      if (text || skipped) result[key] = { text, skipped };
    });
    return result;
  }

  function sentenceAround(text, index) {
    const start = Math.max(text.lastIndexOf('\n', index - 1) + 1, 0);
    let end = text.indexOf('\n', index);
    if (end === -1) end = text.length;
    return text.slice(start, end).trim().slice(0, 200);
  }

  /** 매치가 있는 줄과 앞뒤 줄 — '인접 문맥'까지 보고 판단할 때 쓴다(app/gap.py 와 같다). */
  function contextAround(text, index) {
    const lines = String(text).split('\n');
    let offset = 0;
    for (let i = 0; i < lines.length; i += 1) {
      if (offset <= index && index <= offset + lines[i].length) {
        return lines.slice(Math.max(0, i - 1), i + 2).join('\n');
      }
      offset += lines[i].length + 1;
    }
    return String(text).slice(index, index + 200);
  }

  /** 같은 문장·인접 줄에 이미 기준(%)·양식명·수신·참조 명단이 적혀 있으면 묻지 않는다.
   *  규칙은 data/checklist.json 의 vague_guards (app/checklist.py VAGUE_GUARDS 에서 내보냄). */
  function vagueAnswered(pattern, phrase, text, index, guards) {
    const guard = (guards && guards[pattern]) || {};
    const context = phrase + '\n' + contextAround(text, index);
    const any = guard.skip_if_any || [];
    if (any.some((rule) => test(rule, context, 'i'))) return true;
    const all = guard.skip_if_all || [];
    return all.length > 0 && all.every((rule) => test(rule, context, 'i'));
  }

  function guessDimension(sentence, dims) {
    let best = 'exception';
    let bestScore = 0;
    dims.forEach((dim) => {
      const score = dim.signals.filter((signal) =>
        signal.patterns.some((pattern) => firstMatch(pattern, sentence, 'i'))).length;
      if (score > bestScore) { best = dim.key; bestScore = score; }
    });
    for (const [pattern, key] of GUESS_HINTS) {
      if (test(pattern, sentence) && dims.some((dim) => dim.key === key)) return key;
    }
    return best;
  }

  function vagueQuestion(phrase, sentence) {
    const short = sentence.length <= 60 ? sentence : sentence.slice(0, 57) + '…';
    if (phrase.indexOf('특이') !== -1 || phrase.indexOf('이상') !== -1) {
      return '“' + short + '” — 어떤 상황을 특이사항·이상으로 보는지 기준을 숫자로 알려 주세요'
        + '(예: 일정이 며칠 이상 지연될 때, 금액이 몇 %·몇 원 변동될 때, 특정 유형의 민원이 들어올 때). '
        + '그때 어떤 보고 양식(서식)을 써서 어느 경로(메신저·메일·전화)로, 누구에게 보고하는지도요.';
    }
    if (phrase.indexOf('관련자') !== -1 || phrase.indexOf('관계자') !== -1 || phrase.indexOf('배포') !== -1) {
      return '“' + short + '” — 공유 대상이 누구인지 알려 주세요. 수신·참조(CC) 명단이나 사내 배포 그룹명, '
        + '원본 파일 그대로 보내는지 PDF 등으로 변환해서 보내는지, '
        + '제목·본문에 늘 쓰는 고정 양식이 있는지도요.';
    }
    if (phrase.indexOf('문의') !== -1 || phrase.indexOf('참고') !== -1) {
      return '“' + short + '”라고 적혀 있는데, 그 정보를 문서 안에 옮겨 적을 수 있을까요? 후임자가 바로 쓸 수 있어야 합니다.';
    }
    if (phrase.indexOf('유선') !== -1 || phrase.indexOf('전화') !== -1 || phrase.indexOf('구두') !== -1) {
      return '“' + short + '” — 누구에게 어떤 번호로 확인하는 것인지, 확인한 결과를 어디에 남기는지 알려 주세요. 담당자가 부재할 때는 누가 대신 확인하는지도요.';
    }
    if (['정기', '주기', '수시', '매번', '때때로', '때마다'].some((word) => phrase.indexOf(word) !== -1)) {
      return '“' + short + '” — \'' + phrase + '\'가 정확히 언제인지 알려 주세요. 매주라면 무슨 요일, 매월이라면 며칠, 분기라면 몇 월인지요. 그날이 주말·공휴일이면 언제까지 하는지도요.';
    }
    if (phrase.indexOf('관행') !== -1 || phrase.indexOf('관례') !== -1) {
      return '“' + short + '” — 그 관행이 언제부터인지, 지금도 그렇게 하는지, 문서로 남은 근거(규정·예규·사내 공지)가 있는지 알려 주세요. 근거가 없으면 제가 잘못해도 판단 기준을 댈 수가 없습니다.';
    }
    if (phrase.indexOf('별도') !== -1 || phrase.indexOf('따로') !== -1) {
      return '“' + short + '” — \'별도\'가 무엇을, 어느 시스템·메일에, 어떤 양식으로 하는 것인지 알려 주세요. 결재를 거치는지, 마감이 정해져 있는지도요.';
    }
    if (phrase.indexOf('상황') !== -1 || phrase.indexOf('경우') !== -1 || phrase.indexOf('따라') !== -1) {
      return '“' + short + '”에서 \'상황\'이 구체적으로 무엇을 말하는지, 어떤 조건일 때 그렇게 하는지 알려 주세요.';
    }
    if (phrase.indexOf('추후') !== -1 || phrase.indexOf('미정') !== -1 || phrase.indexOf('확인') !== -1) {
      return '“' + short + '” — 아직 정해지지 않은 부분은 언제, 누가 정하는지와 그때까지 어떻게 처리하는지 알려 주세요.';
    }
    if (phrase.indexOf('대부분') !== -1 || phrase.indexOf('보통') !== -1) {
      return '“' + short + '”에서 \'예외\'에 해당하는 경우는 어떤 경우인지 알려 주세요.';
    }
    if (phrase.indexOf('규정') !== -1 || phrase.indexOf('지침') !== -1) {
      return '“' + short + '” — 어느 규정의 몇 조인지, 규정에 없는 예외는 무엇을 기준으로 하는지 알려 주세요. 개정되면 어디서 확인하는지도요.';
    }
    if (phrase.indexOf('재량') !== -1 || phrase.indexOf('편한') !== -1) {
      return '“' + short + '” — 제가 어디까지 정해서 처리해도 되는지, 넘기 전에 누구에게 말해야 하는지 알려 주세요.';
    }
    return '“' + short + '” 부분을 조금 더 구체적으로 알려 주세요. 후임자가 같은 판단을 할 수 있을 만큼요.';
  }

  /** 2단계 결과. chk 는 data/checklist.json (12항목 신호·질문 은행). */
  CORE.assess = function assess(draft, answers, chk) {
    const dims = chk.dimensions;
    const vaguePatterns = chk.vague_patterns;
    const lines = contentLines(draft);
    const body = lines.join('\n');
    const answered = normalizeAnswers(answers);

    const coverage = [];
    const questions = [];

    dims.forEach((dim) => {
      const hits = [];
      const missing = [];
      dim.signals.forEach((signal) => {
        const matched = lines.filter((line) =>
          signal.patterns.some((pattern) => firstMatch(pattern, line, 'i')));
        const strong = matched.filter((line) => !isVague(line, vaguePatterns, chk.vague_guards));
        if (strong.length) hits.push(signal);
        else missing.push(signal);
      });

      const totalWeight = dim.signals.reduce((sum, signal) => sum + signal.weight, 0) || 1;
      const hitWeight = hits.reduce((sum, signal) => sum + signal.weight, 0);
      const draftRatio = pyRound(hitWeight / totalWeight, 2);

      const effectiveHits = hits.slice();
      missing.forEach((signal) => {
        const qid = dim.key + '::' + signal.key;
        const answer = answered[qid];
        if (answer && answer.text) effectiveHits.push(signal);
      });

      const baseAnswer = answered[dim.key + '::base'];
      if (baseAnswer && baseAnswer.text) {
        missing.slice(0, 2).forEach((signal) => {
          if (!effectiveHits.includes(signal)) effectiveHits.push(signal);
        });
      }
      const effectiveWeight = effectiveHits.reduce((sum, signal) => sum + signal.weight, 0);
      const effectiveRatio = pyRound(effectiveWeight / totalWeight, 2);

      const status = !hits.length ? 'missing' : (draftRatio >= 0.6 ? 'covered' : 'partial');
      coverage.push({
        key: dim.key,
        label: dim.label,
        summary: dim.summary,
        status,
        draft_ratio: draftRatio,
        effective_ratio: effectiveRatio,
        hits: hits.map((signal) => ({ key: signal.key, label: signal.label })),
        missing: missing.map((signal) => ({ key: signal.key, label: signal.label })),
        guide: dim.guide,
        misses: dim.misses.slice(),
        example: dim.example,
      });

      if (!hits.length) {
        questions.push({
          id: dim.key + '::base',
          dimension: dim.key,
          dimension_label: dim.label,
          question: dim.base_question,
          why: dim.why,
          priority: 'high',
          evidence: '',
          hint: dim.example,
          source: 'rule',
        });
      } else {
        missing.slice(0, 2).forEach((signal) => {
          questions.push({
            id: dim.key + '::' + signal.key,
            dimension: dim.key,
            dimension_label: dim.label,
            question: (dim.signal_questions || {})[signal.key] || dim.base_question,
            why: dim.why,
            priority: draftRatio < 0.5 ? 'high' : 'normal',
            evidence: signalEvidence(lines, signal.patterns) || '',
            hint: dim.example,
            source: 'rule',
            signal: signal.label,
          });
        });
      }
    });

    // 모호 표현 되묻기
    const vague = [];
    vaguePatterns.forEach(([pattern, reason], idx) => {
      const rx = compile(pattern, 'gi');
      if (!rx) return;
      let occ = 0;
      let found;
      while ((found = rx.exec(body)) !== null) {
        if (occ >= 2) break;
        const phrase = found[0];
        const occNow = occ;
        occ += 1;
        if (found.index === rx.lastIndex) rx.lastIndex += 1;   // 빈 매치 무한 반복 방지
        const sentence = sentenceAround(body, found.index);
        if (!sentence) continue;
        if (vagueAnswered(pattern, phrase, body, found.index, chk.vague_guards)) continue;
        const dimKey = (chk.vague_dimensions && chk.vague_dimensions[pattern])
          || guessDimension(sentence, dims);
        const dim = dims.find((item) => item.key === dimKey) || dims[0];
        vague.push({
          id: 'vague::' + idx + '::' + occNow,
          dimension: dimKey,
          dimension_label: dim.label,
          question: vagueQuestion(phrase, sentence),
          why: "'" + phrase + "'라고만 적혀 있어 후임자가 판단할 수 없습니다(" + reason + ').',
          priority: (phrase.indexOf('문의') !== -1 || phrase.indexOf('참고') !== -1) ? 'high' : 'normal',
          evidence: sentence.slice(0, 160),
          hint: '',
          source: 'vague',
          signal: '모호 표현',
        });
      }
    });

    const seenDims = new Set();
    const picked = [];
    vague.forEach((item) => {
      if (seenDims.has(item.dimension)) return;
      seenDims.add(item.dimension);
      picked.push(item);
    });
    /* 문장 단위 되묻기(모호 표현)는 빈틈 질문 16개 자리와 별도로 최대 4개까지 더한다.
       인계자가 쓴 그 문장을 그대로 짚는 질문이라, 빈틈 질문에 밀려 사라지면 안 된다. */
    const vagueOnly = picked.slice(0, MAX_VAGUE_QUESTIONS);

    const order = {};
    dims.forEach((dim, index) => { order[dim.key] = index; });
    const ruleOnly = questions.filter((q) => q.source !== 'vague').slice(0, MAX_RULE_QUESTIONS);
    const limited = ruleOnly.concat(vagueOnly);
    limited.sort((a, b) => {
      const pa = a.priority === 'high' ? 0 : 1;
      const pb = b.priority === 'high' ? 0 : 1;
      if (pa !== pb) return pa - pb;
      const oa = order[a.dimension] == null ? 99 : order[a.dimension];
      const ob = order[b.dimension] == null ? 99 : order[b.dimension];
      return oa - ob;
    });

    limited.forEach((question) => {
      const answer = answered[question.id];
      question.answer = answer ? answer.text : '';
      question.skipped = !!(answer && answer.skipped);
      question.status = (answer && answer.text) ? 'answered' : (question.skipped ? 'skipped' : 'unanswered');
    });

    const core = limited.filter((q) => q.priority === 'high');
    const stats = {
      total: limited.length,
      answered: limited.filter((q) => q.status === 'answered').length,
      skipped: limited.filter((q) => q.status === 'skipped').length,
      unanswered: limited.filter((q) => q.status === 'unanswered').length,
      core_total: core.length,
      core_answered: core.filter((q) => q.status === 'answered').length,
      core_unanswered: core.filter((q) => q.status === 'unanswered').length,
    };

    const draftScore = pyRound(coverage.reduce((sum, row) => sum + row.draft_ratio, 0) / coverage.length, 2);
    const effectiveScore = pyRound(coverage.reduce((sum, row) => sum + row.effective_ratio, 0) / coverage.length, 2);

    return {
      coverage,
      questions: limited,
      vague,
      stats,
      summary: {
        dimensions: coverage.length,
        covered: coverage.filter((row) => row.status === 'covered').length,
        partial: coverage.filter((row) => row.status === 'partial').length,
        missing: coverage.filter((row) => row.status === 'missing').length,
        draft_score: draftScore,
        effective_score: effectiveScore,
      },
    };
  };

  /* ================================================================== */
  /* 3) 약관·규정 조항 찾기 (app/terms.py)                              */
  /* ================================================================== */

  const SPACE_RE = /\s+/g;

  function tokenize(text) {
    const words = String(text || '').match(/[가-힣]{2,}|[A-Za-z]{3,}/g) || [];
    const tokens = [];
    words.forEach((word) => {
      let token = word.toLowerCase();
      const particles = CORE._particles || [];
      for (const particle of particles) {
        if (token.length > particle.length + 1 && token.endsWith(particle)) {
          token = token.slice(0, -particle.length);
          break;
        }
      }
      if (token.length >= 2 && !(CORE._stopwords && CORE._stopwords.has(token))) tokens.push(token);
    });
    return tokens;
  }

  function splitSentences(text) {
    const sentences = [];
    String(text || '').split('\n').forEach((raw) => {
      const line = stripChars(raw, ' -•·\t');
      if (!line) return;
      if (line.startsWith('#')) return;
      if (line.toUpperCase().startsWith('TODO')) return;
      if (test(META_LINE_RE, line)) return;
      const pieces = splitByLookbehind(line);
      pieces.forEach((piece) => {
        const trimmed = stripChars(piece, ' -•·\t');
        if (trimmed.length < 8) return;
        if (!test('[가-힣]{2,}', trimmed)) return;
        sentences.push(trimmed);
      });
    });
    return sentences;
  }

  function splitByLookbehind(line) {
    const rx = compile('(?<=[.다요음])\\s+|(?<=[\\)\\]])\\s+', 'g');
    if (!rx) return [line];       // lookbehind 미지원 브라우저: 줄 단위로만 나눈다
    return line.split(rx);
  }

  function termVariants(term) {
    const base = String(term).replace(SPACE_RE, '');
    const variants = [base];
    if (base.indexOf('의') !== -1 && base.length >= 4) variants.push(base.split('의').join(''));
    ((CORE._aliases || {})[base] || []).forEach((alias) => variants.push(alias));
    return variants.filter((value, index) => variants.indexOf(value) === index);
  }

  function sentenceTerms(compactSentence, termsDict) {
    const found = [];
    Object.keys(termsDict).forEach((term) => {
      if (term.length >= 2 && compactSentence.indexOf(term) !== -1) {
        found.push({ term, weight: termsDict[term], variants: termVariants(term) });
      }
    });
    found.sort((a, b) => b.weight - a.weight);
    return found;
  }

  function confidence(score) {
    if (score >= 9.0) return '높음';
    if (score >= 5.0) return '중간';
    return '낮음';
  }

  function cleanText(text) {
    return String(text || '').replace(/[ \t]+/g, ' ').replace(/\n{2,}/g, '\n').trim();
  }

  function excerpt(text, terms, words, limit) {
    const max = limit || 320;
    const body = cleanText(text);
    if (body.length <= max) return body;
    let position = -1;
    [...(terms || []), ...(words || [])].forEach((needle) => {
      if (!needle) return;
      const found = body.indexOf(needle);
      if (found !== -1 && (position === -1 || found < position)) position = found;
    });
    if (position === -1) return body.slice(0, max) + '…';
    const start = Math.max(0, position - 80);
    return (start ? '…' : '') + body.slice(start, start + max) + '…';
  }

  function unitLocation(unit) {
    const parts = [unit.article_no];
    if (unit.title) parts.push('(' + unit.title + ')');
    if (unit.paragraph) parts.push(unit.paragraph);
    parts.push(unit.printed_page + '쪽');
    if (unit.chapter) parts.push(unit.chapter);
    return parts.join(' · ');
  }

  function packCandidate(candidate) {
    const unit = candidate.unit;
    return {
      article_no: unit.article_no,
      title: unit.title,
      chapter: unit.chapter,
      paragraph: unit.paragraph,
      printed_page: unit.printed_page,
      location: unit.location,
      text: unit.text,
      excerpt: candidate.excerpt,
      score: candidate.score,
      confidence: candidate.confidence,
      matched_terms: candidate.matched_terms,
      matched_words: candidate.matched_words,
      kind: unit.kind,
    };
  }

  /**
   * 규정 1건(내장 샘플)에 대해 초안 문장마다 근거 후보 조문을 찾는다.
   * reg 는 data/regulation.json — 조문 단위·IDF·용어 가중치가 미리 들어 있다.
   */
  CORE.matchRegulation = function matchRegulation(reg, handoverText, options) {
    const opts = options || {};
    const topK = opts.top_k || 3;
    const threshold = opts.threshold == null ? 2.4 : opts.threshold;

    CORE._particles = reg.particles;
    CORE._stopwords = new Set(reg.stopwords);
    CORE._aliases = reg.aliases;

    const idf = reg.idf;
    const termsDict = reg.terms;
    const sentences = splitSentences(handoverText);

    const prepared = reg.units.map((unit) => {
      const tokens = unit.tokens;
      const compact = (unit.text + ' ' + unit.title).replace(SPACE_RE, '');
      const compactTitle = unit.title.replace(SPACE_RE, '');
      return { unit, tokens, tokenSet: new Set(tokens), length: tokens.length, compact, compactTitle };
    });
    const averageLength = prepared.length
      ? prepared.reduce((sum, item) => sum + item.length, 0) / prepared.length
      : 1;
    const k1 = 1.4;
    const b = 0.7;

    const results = [];

    sentences.forEach((sentence) => {
      const sentenceTokens = new Set(tokenize(sentence));
      if (!sentenceTokens.size) return;
      const compactSentence = sentence.replace(SPACE_RE, '');
      const candidates = sentenceTerms(compactSentence, termsDict);
      const scored = [];

      prepared.forEach((item) => {
        const shared = [];
        sentenceTokens.forEach((token) => { if (item.tokenSet.has(token)) shared.push(token); });
        const domainHits = candidates
          .filter((candidate) => candidate.variants.some((variant) => item.compact.indexOf(variant) !== -1))
          .map((candidate) => ({ term: candidate.term, weight: candidate.weight }));
        if (!shared.length && !domainHits.length) return;
        const strongShared = shared.filter((token) => (idf[token] || 0) >= 1.1);
        if (!domainHits.length && strongShared.length < 2) return;

        let score = 0;
        shared.forEach((token) => {
          let tf = 0;
          item.tokens.forEach((value) => { if (value === token) tf += 1; });
          const denominator = tf + k1 * (1 - b + b * item.length / Math.max(averageLength, 1));
          score += (idf[token] == null ? 0.5 : idf[token]) * (tf * (k1 + 1)) / Math.max(denominator, 0.001);
        });

        const titleTokens = new Set(tokenize(item.unit.title));
        let titleHits = 0;
        shared.forEach((token) => { if (titleTokens.has(token)) titleHits += 1; });
        score += 1.2 * titleHits;

        const weightSum = domainHits.slice(0, 2).reduce((sum, hit) => sum + hit.weight, 0);
        score += 1.6 * Math.min(weightSum / 3.0, 2.0);

        const titleTermHits = domainHits.filter((hit) =>
          termVariants(hit.term).some((variant) => item.compactTitle.indexOf(variant) !== -1)).length;
        score += 0.6 * Math.min(titleTermHits, 2);

        if (score > 0) {
          const strongWords = shared
            .filter((token) => (idf[token] || 0) >= 1.1)
            .sort((left, right) => (idf[right] || 0) - (idf[left] || 0))
            .slice(0, 6);
          scored.push({ score, unit: item.unit, hits: domainHits, words: strongWords, titleHits });
        }
      });

      scored.sort((left, right) => right.score - left.score);
      const best = [];
      scored.slice(0, topK).forEach((row, rank) => {
        if (row.score < threshold) return;
        if (rank > 0 && scored.length && row.score < scored[0].score * 0.55) return;
        let conf = confidence(row.score);
        if (row.titleHits === 0 && conf === '높음') conf = '중간';
        best.push({
          unit: row.unit,
          score: pyRound(row.score, 2),
          confidence: conf,
          matched_terms: row.hits.map((hit) => hit.term),
          matched_words: row.words,
          excerpt: excerpt(row.unit.text, row.hits.map((hit) => hit.term), row.words),
        });
      });

      if (best.length) {
        results.push({
          sentence,
          primary: best[0],
          alternatives: best.slice(1),
          confidence: best[0].confidence,
        });
      }
    });

    const matchedArticles = new Map();
    results.forEach((item) => {
      [item.primary, ...item.alternatives].forEach((candidate) => {
        const unit = candidate.unit;
        const key = unit.article_no || ('p.' + unit.printed_page);
        if (!matchedArticles.has(key)) {
          matchedArticles.set(key, {
            article_no: unit.article_no,
            title: unit.title,
            chapter: unit.chapter,
            printed_page: unit.printed_page,
            sentences: 0,
            location: unit.location,
          });
        }
        matchedArticles.get(key).sentences += 1;
      });
    });

    return {
      matches: results.map((item) => ({
        sentence: item.sentence,
        primary: packCandidate(item.primary),
        alternatives: item.alternatives.map(packCandidate),
        confidence: item.confidence,
      })),
      stats: {
        sentences: sentences.length,
        matched: results.length,
        articles: matchedArticles.size,
      },
      articles: Array.from(matchedArticles.values()).sort((left, right) => right.sentences - left.sentences),
      disclaimer: reg.disclaimer,
      regulation: reg.summary,
    };
  };

  CORE.splitSentences = splitSentences;
  CORE.tokenize = tokenize;

  //: app/terms.py DOMAIN_TERMS — 업무 용어 → 가중치(어느 기관 규정에도 쓰는 말만).
  const REG_DOMAIN_TERMS = {
    "계약": 1.2, "계약변경": 2.8, "계약기간": 2.2, "계약해지": 3.0, "해지": 2.4, "해약": 2.4, "갱신": 2.0, "승계": 2.4, "양도": 2.2,
    "명의변경": 3.2, "위약금": 2.8, "보증금": 2.4, "손해배상": 2.8, "면책": 2.2, "손해": 1.8, "이의신청": 3.0, "이의제기": 3.0,
    "재심": 2.2, "통지": 1.8, "공고": 1.8, "동의": 1.4, "취소": 2.0, "철회": 2.0, "반려": 2.4, "해제": 2.0, "정지": 2.0,
    "중지": 2.0, "제한": 1.8, "반환": 2.0, "이관": 1.8, "요금": 1.6, "청구": 1.8, "납부": 2.0, "납기": 2.2, "연체": 2.4,
    "환불": 2.4, "과오납": 2.6, "정산": 2.0, "감액": 2.2, "부가금": 2.2, "세금계산서": 2.4, "예산": 1.8, "집행": 1.8, "품의": 2.0,
    "검수": 2.2, "지급": 1.8, "원가": 1.8, "회계": 1.8, "결산": 2.0, "단가": 2.0, "물품": 1.8, "용역": 1.8, "발주": 2.0,
    "입찰": 2.2, "견적": 2.2, "공급정지": 2.8, "공급중지": 2.8, "검침": 2.8, "계량기": 2.6, "채용": 2.2, "인사": 1.8, "발령": 2.2,
    "전보": 2.2, "징계": 2.4, "평가": 1.6, "교육": 1.6, "근태": 2.0, "휴가": 1.8, "급여": 2.2, "수당": 2.0, "퇴직": 2.2,
    "복무": 2.2, "수습": 2.0, "안전": 1.6, "재해": 2.2, "점검": 1.8, "사고": 1.8, "위험": 1.8, "보안": 1.8, "개인정보": 2.6,
    "비밀": 2.0, "정보보호": 2.4, "접근권한": 2.4, "인증": 2.0, "유출": 2.4, "침해": 2.4, "파기": 2.2, "적용범위": 2.0, "개정": 2.0,
    "폐지": 2.2, "시행": 1.6, "위임": 2.2, "준용": 2.2, "예외": 1.6, "기한": 1.8, "지연": 1.8, "배상": 2.0, "책임": 1.2,
    "권한": 1.8, "승인": 1.4, "결재": 1.8, "협의": 1.2, "민원": 2.0, "고객": 0.6, "이용자": 0.8, "회원": 0.8, "신청": 0.8,
    "변경": 0.8, "보관": 1.6,
  };

  //: app/terms.py TERM_ALIASES — 같은 뜻으로 쓰는 다른 표기.
  const REG_TERM_ALIASES = {
    "명의변경": ["계약자의변경", "계약자변경"],
    "계약자변경": ["계약자의변경", "명의변경"],
    "계약해지": ["해지", "해약"],
    "해지": ["계약해지", "해약"],
    "이의신청": ["이의제기"],
    "이의제기": ["이의신청"],
    "과오납": ["재계산", "환불", "과다납부"],
    "환불": ["재계산", "과오납"],
    "공급정지": ["공급의중지", "공급중지", "사용의제한"],
    "검침": ["검침일"],
    "계량기": ["전력량계", "미터기"],
    "연체료": ["연체"],
    "반려": ["반송", "거부"],
  };

  const REG_PARTICLES = [
    "으로서", "으로써", "에서는", "에게는", "이라고", "라고는", "부터", "까지", "에서", "에게", "으로", "로는", "에는", "하고", "한다", "하여",
    "되는", "입니다", "합니다", "이다", "있다", "없다", "보다", "처럼", "만큼", "및", "은", "는", "이", "가", "을", "를", "의", "에", "로",
    "와", "과", "도", "만", "한",
  ];

  const REG_STOPWORDS = [
    "검토", "것입니다", "결과", "경우", "경우에는", "관련", "관리", "관하여", "그것", "그러나", "그리고", "내용", "누구", "다음", "담당", "대부분",
    "대하여", "됩니다", "등록", "따라서", "때문", "때문에", "또는", "무엇", "문의", "보통", "부분", "사용", "신청", "안내", "어떤", "언제", "업무",
    "없습니다", "요청", "위하여", "이것", "이하", "있습니다", "저것", "접수", "정도", "진행", "처리", "합니다", "해당", "확인",
  ];

  //: 조문 제목·장 이름에서 용어를 뽑을 때 빼는 말(어느 규정에나 붙어 변별력이 없다).
  const REG_TITLE_STOPWORDS = [
    "개요", "경우", "관련", "그밖", "기본", "기준", "기타", "기타의", "내용", "목적", "및", "방법", "별표", "부칙", "사항", "서식", "양식",
    "예외", "원칙", "일반", "적용", "적용범위", "절차", "정의", "조치", "총칙", "특례", "해당",
  ];

  const REG_DYNAMIC_TERM_MAX = 3.2;   // app/terms.py DYNAMIC_TERM_MAX
  const REG_DYNAMIC_TERM_MIN = 1.8;   // app/terms.py DYNAMIC_TERM_MIN
  const REG_DISCLAIMER = "이 결과는 법적 판단이 아니라 확인이 필요한 지점과 근거 후보를 짚어 주는 검토 보조입니다. 실제 적용 여부는 원문 조항과 사내 규정을 직접 확인하세요.";


  /* ================================================================== */
  /* 3-b) 올린 규정 파일 해석 (app/terms.py parse_regulation)            */
  /* ================================================================== */

  //: 조문 머리 — `제12조 (제목)`, `제12조의2 [제목]`, `제12조 <삭제>`.
  const REG_ARTICLE_RE = /^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*(\(\s*[^\)\n]{0,40}\)|\[\s*[^\]\n]{0,40}\]|<삭\s*제>)/gm;
  //: 장 머리 — `제3장 전결 및 대결`.
  const REG_CHAPTER_RE = /^제\s*(\d+)\s*장\s+(\S[^\n]{1,40})$/gm;
  //: 별표 머리 — `별표 1. 교육훈련비 지급 기준`.
  const REG_ANNEX_RE = /^별표\s*(\d+)\s*[.．]\s*([^\n]{2,40})$/gm;
  //: 항 표시 — ①②③ … 가 있으면 항 단위로 끊는다(조문 1개를 여러 검색 단위로).
  const REG_PARA_RE = /(?=[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]\s?)/;
  const REG_TOC_RE = /·{3,}/;

  /** 규정 문서를 조문 단위로 나눌 때 쓰는 토큰(사전은 app/terms.py 와 같은 값). */
  function regTokenize(text) {
    const words = String(text || '').match(/[가-힣]{2,}|[A-Za-z]{3,}/g) || [];
    const tokens = [];
    words.forEach((word) => {
      let token = word.toLowerCase();
      for (const particle of REG_PARTICLES) {
        if (token.length > particle.length + 1 && token.endsWith(particle)) {
          token = token.slice(0, -particle.length);
          break;
        }
      }
      if (token.length >= 2 && REG_STOPWORDS.indexOf(token) === -1) tokens.push(token);
    });
    return tokens;
  }

  /** 목차(`제12조 …… 5`)가 있으면 조문별 인쇄 쪽수를 읽는다(PDF 규정에서 쪽 표시를 맞춘다). */
  function regTocEntries(pages) {
    const entries = new Map();
    let chapter = '';
    pages.slice(0, 15).forEach((page) => {
      const text = String(page || '');
      if (!REG_TOC_RE.test(text) && text.indexOf('CONTENTS') === -1) return;
      text.split('\n').forEach((raw) => {
        const line = raw.trim();
        if (!line) return;
        if (REG_TOC_RE.test(line)) {
          const head = line.match(/^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?/);
          const pageNo = line.match(/(\d+)\s*$/);
          if (head && pageNo) {
            entries.set(head[1] + '|' + (head[2] || ''), { chapter, page: parseInt(pageNo[1], 10) });
          }
          return;
        }
        const mark = line.match(/^제\s*(\d+)\s*장\s+(\S[^\n]{1,40})$/);
        if (mark) chapter = '제' + mark[1] + '장 ' + mark[2].trim();
      });
    });
    return entries;
  }

  function regClean(text) {
    return String(text || '').replace(/[ \t]+/g, ' ').replace(/\n{2,}/g, '\n').trim();
  }

  /** 조문 구조가 없는 문서(장·절만 있는 사내 가이드)는 쪽·문단 단위로 끊는다. */
  function regBlockUnits(pages, bodyPages, size) {
    const limit = size || 700;
    const units = [];
    bodyPages.forEach((index) => {
      let text = String(pages[index] || '').trim();
      while (text) {
        const chunk = text.slice(0, limit);
        text = text.slice(limit);
        if (chunk.trim()) {
          units.push({
            article_no: '', title: '', chapter: '', paragraph: '',
            printed_page: index + 1, pdf_page: index + 1, kind: 'block',
            text: regClean(chunk),
          });
        }
      }
    });
    return units;
  }

  /** 단위 목록에서 IDF(BM25)를 만든다 — app/terms.py Regulation.build_idf 와 같은 식. */
  function regBuildIdf(units) {
    const df = Object.create(null);
    units.forEach((unit) => {
      const seen = new Set(regTokenize(unit.text));
      seen.forEach((token) => { df[token] = (df[token] || 0) + 1; });
    });
    const total = Math.max(units.length, 1);
    const idf = Object.create(null);
    Object.keys(df).forEach((token) => { idf[token] = Math.log(1 + total / (1 + df[token])); });
    return idf;
  }

  /** 조문 제목·장 이름을 핵심 명사로 나눈다(괄호 안 병기 등은 버린다). */
  function regTitleWords(text) {
    const cleaned = String(text || '').replace(/[\(\[](?:[^\)\]]{0,30})[\)\]]/g, ' ');
    const words = [];
    cleaned.split(/[^가-힣A-Za-z0-9]+/).forEach((raw) => {
      if (!raw) return;
      let token = raw.toLowerCase();
      for (const particle of REG_PARTICLES) {
        if (token.length > particle.length + 1 && token.endsWith(particle)) {
          token = token.slice(0, -particle.length);
          break;
        }
      }
      if (token.length < 2) return;
      if (REG_TITLE_STOPWORDS.indexOf(token) !== -1) return;
      if (REG_STOPWORDS.indexOf(token) !== -1) return;
      words.push(token);
    });
    return words;
  }

  /** 제목 하나에서 용어 후보를 뽑는다. 이웃한 말을 붙인 복합어도 담는다. */
  function regTitleTerms(text) {
    const words = regTitleWords(text);
    const terms = new Map();
    words.forEach((word) => { terms.set(word, [word]); });
    for (let index = 0; index < words.length - 1; index += 1) {
      const compound = words[index] + words[index + 1];
      if (compound.length >= 3 && compound.length <= 14 && !terms.has(compound)) {
        terms.set(compound, [words[index], words[index + 1]]);
      }
    }
    return terms;
  }

  /** 제목에 드물게 쓰인 용어일수록, 본문에서도 드문 용어일수록 높은 가중치. */
  function regDynamicWeight(parts, titleDf, totalTitles, idf) {
    const rarity = 1 - (titleDf - 1) / Math.max(totalTitles - 1, 1);
    let body = parts.length === 1 ? idf[parts[0]] : null;
    if (body == null) {
      const known = parts.map((part) => idf[part]).filter((value) => value != null);
      body = known.length ? Math.max.apply(null, known) : 1.2;
    }
    const weight = 1.2 + 0.9 * Math.min(body, 4.0) / 4.0 + 0.7 * rarity;
    return pyRound(Math.min(REG_DYNAMIC_TERM_MAX, weight), 2);
  }

  /** 규정의 조문 제목·장 이름에서 그 문서의 업종·기관 용어를 뽑는다. */
  function regDomainTerms(units, idf) {
    const titles = [];
    const chapters = [];
    const seenTitle = new Set();
    const seenChapter = new Set();
    units.forEach((unit) => {
      const title = String(unit.title || '').trim();
      if (title && !seenTitle.has(title)) { seenTitle.add(title); titles.push(title); }
      const chapter = String(unit.chapter || '').trim();
      if (chapter && !seenChapter.has(chapter)) { seenChapter.add(chapter); chapters.push(chapter); }
    });

    const partsOf = new Map();
    const df = Object.create(null);
    titles.forEach((title) => {
      regTitleTerms(title).forEach((parts, term) => {
        if (!partsOf.has(term)) partsOf.set(term, parts);
        df[term] = (df[term] || 0) + 1;
      });
    });

    const totalTitles = Math.max(titles.length, 1);
    const terms = Object.create(null);
    Object.keys(df).forEach((term) => {
      const weight = regDynamicWeight(partsOf.get(term) || [term], df[term], totalTitles, idf);
      if (weight >= REG_DYNAMIC_TERM_MIN) terms[term] = weight;
    });
    chapters.forEach((chapter) => {
      regTitleTerms(chapter).forEach((parts, term) => {
        if (term in terms) return;
        const weight = regDynamicWeight(parts, 1, totalTitles, idf) - 0.4;
        if (weight >= REG_DYNAMIC_TERM_MIN) terms[term] = pyRound(weight, 2);
      });
    });
    return terms;
  }

  /** 규정 파일 본문에서 조문 단위·IDF·용어 사전을 만든다(서버 parse_regulation 과 같은 규칙). */
  CORE.buildRegulation = function buildRegulation(parsed, options) {
    const opts = options || {};
    const doc = parsed || {};
    const pages = (doc.pages && doc.pages.length) ? doc.pages : [String(doc.text || '')];
    const toc = regTocEntries(pages);
    const tocPages = new Set();
    pages.slice(0, 15).forEach((page, index) => {
      const text = String(page || '');
      if (REG_TOC_RE.test(text) || text.indexOf('CONTENTS') !== -1) tocPages.add(index);
    });
    const bodyPages = [];
    for (let index = 0; index < pages.length; index += 1) {
      if (!tocPages.has(index)) bodyPages.push(index);
    }

    const offsets = [];
    const chunks = [];
    let position = 0;
    bodyPages.forEach((index) => {
      chunks.push(String(pages[index] || ''));
      offsets.push([position, index]);
      position += String(pages[index] || '').length + 1;
    });
    const flat = chunks.join('\n');
    const starts = offsets.map((pair) => pair[0]);

    function pageAt(offset) {
      if (!starts.length) return 1;
      let low = 0;
      let high = starts.length;
      while (low < high) {
        const mid = (low + high) >> 1;
        if (starts[mid] <= offset) low = mid + 1;
        else high = mid;
      }
      const index = low - 1;
      return offsets[Math.max(index, 0)][1] + 1;
    }

    const heads = [];
    [['article', REG_ARTICLE_RE], ['annex', REG_ANNEX_RE]].forEach(([kind, pattern]) => {
      pattern.lastIndex = 0;
      let found;
      while ((found = pattern.exec(flat)) !== null) {
        heads.push({ start: found.index, end: found.index + found[0].length, kind, match: found });
        if (found.index === pattern.lastIndex) pattern.lastIndex += 1;
      }
    });
    heads.sort((left, right) => left.start - right.start);

    const chapterMarks = [];
    REG_CHAPTER_RE.lastIndex = 0;
    let chapterFound;
    while ((chapterFound = REG_CHAPTER_RE.exec(flat)) !== null) {
      chapterMarks.push({
        start: chapterFound.index,
        title: '제' + chapterFound[1] + '장 ' + chapterFound[2].trim(),
      });
      if (chapterFound.index === REG_CHAPTER_RE.lastIndex) REG_CHAPTER_RE.lastIndex += 1;
    }
    const chapterStarts = chapterMarks.map((mark) => mark.start);

    function chapterAt(offset) {
      let low = 0;
      let high = chapterStarts.length;
      while (low < high) {
        const mid = (low + high) >> 1;
        if (chapterStarts[mid] <= offset) low = mid + 1;
        else high = mid;
      }
      const index = low - 1;
      return index >= 0 ? chapterMarks[index].title : '';
    }

    const firstBody = bodyPages.length ? bodyPages[0] : 0;
    const pageOffset = Math.max(0, firstBody);

    let units = [];
    heads.forEach((head, index) => {
      const stop = index + 1 < heads.length ? heads[index + 1].start : flat.length;
      const body = flat.slice(head.end, stop).trim();
      const found = head.match;
      let articleNo;
      let title;
      let tocInfo;
      if (head.kind === 'article') {
        const number = found[1];
        const sub = found[2];
        articleNo = '제' + number + '조' + (sub ? '의' + sub : '');
        title = String(found[3] || '').trim().replace(/^[\(\[]\s*/, '').replace(/\s*[\)\]]$/, '');
        if (title.indexOf('삭') === 0) title = '삭제';
        tocInfo = toc.get(number + '|' + (sub || '')) || {};
      } else {
        articleNo = '별표 ' + found[1];
        title = String(found[2] || '').trim();
        tocInfo = {};
      }

      const pdfPage = pageAt(head.start);
      const printed = tocInfo.page || Math.max(1, pdfPage - pageOffset);
      const chapter = tocInfo.chapter || chapterAt(head.start);

      let pieces = body.split(REG_PARA_RE).map((piece) => piece.trim()).filter(Boolean);
      if (!pieces.length) pieces = body ? [body] : [];
      if (pieces.length <= 1) {
        units.push({
          article_no: articleNo, title, chapter, paragraph: '',
          printed_page: printed, pdf_page: pdfPage, kind: head.kind,
          text: regClean(body),
        });
        return;
      }
      pieces.forEach((piece) => {
        const marker = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'.indexOf(piece.charAt(0)) !== -1 ? piece.charAt(0) : '';
        units.push({
          article_no: articleNo, title, chapter, paragraph: marker,
          printed_page: printed, pdf_page: pdfPage, kind: head.kind,
          text: regClean(piece),
        });
      });
    });

    const warnings = [];
    let structure = 'article';
    if (!units.length) {
      structure = 'block';
      units = regBlockUnits(pages, bodyPages);
      warnings.push('조문 구조를 찾지 못해 쪽·문단 단위로 나눴습니다. 위치 표시가 조문 번호 대신 쪽수가 됩니다.');
    }

    units.forEach((unit) => {
      unit.location = [unit.article_no, unit.title ? '(' + unit.title + ')' : '', unit.paragraph,
        unit.printed_page + '쪽', unit.chapter].filter(Boolean).join(' · ');
      unit.tokens = regTokenize(unit.text).concat(regTokenize(unit.title));
    });

    const idf = regBuildIdf(units);
    const dynamic = regDomainTerms(units, idf);
    const terms = Object.create(null);
    Object.keys(REG_DOMAIN_TERMS).forEach((term) => { terms[term] = REG_DOMAIN_TERMS[term]; });
    Object.keys(dynamic).forEach((term) => {
      terms[term] = Math.max(dynamic[term], terms[term] || 0);
    });

    const firstPage = String(pages[0] || '');
    const versionMatch = firstPage.match(/(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})/);
    const version = opts.version_label
      || (versionMatch ? versionMatch[1] + '. ' + parseInt(versionMatch[2], 10) + '. ' + parseInt(versionMatch[3], 10) : '');
    const articles = new Set(units.map((unit) => unit.article_no));
    const name = String(opts.name || doc.filename || '올린 규정').trim();

    return {
      summary: {
        id: String(opts.id || ('up-' + Date.now())),
        name,
        filename: String(doc.filename || name),
        source_url: String(opts.source_url || ''),
        note: String(opts.note || '사용자가 올린 규정 파일'),
        version_label: version,
        page_count: pages.length,
        article_count: articles.size,
        unit_count: units.length,
        structure,
        uploaded: true,
        warnings,
      },
      units,
      idf,
      terms,
      particles: REG_PARTICLES.slice(),
      stopwords: REG_STOPWORDS.slice().sort(),
      aliases: REG_TERM_ALIASES,
      disclaimer: REG_DISCLAIMER,
    };
  };

  /* ================================================================== */
  /* 4) 초안 나누기 (app/draftparse.py)                                  */
  /* ================================================================== */

  //: 문서 정보를 담은 머리말 행의 첫 칸 → 내보내기 문서 정보 키
  const META_ROW_KEYS = {
    '인계자': 'author',
    '인수자': 'successor',
    '소속': 'team',
    '부서': 'team',
    '부서·직무': 'team',
    '직무': 'team',
    '인수인계기간': 'period',
  };

  //: 서명·결재란 표시 — 이런 행은 내용이 아니라 서식이다.
  const SIGNATURE_RE = '\\(인\\)|（인）|\\(사인\\)|\\(서명\\)|㊞|날인';

  //: 결재란 머리말로 흔히 쓰는 낱말. 한 행에 둘 이상 있으면 서식 행으로 본다.
  const APPROVAL_WORDS = ['결재', '인계자', '인수자', '팀장', '대표자', '확인자', '승인자'];

  //: 표 머리말 행을 알아보는 낱말. 값 행에는 잘 쓰이지 않는다.
  const HEADER_WORDS = [
    '구분', '항목', '내용', '번호', '일시', '일자', '기간', '상태', '비고', '명칭',
    '위치', '담당', '부서', '역할', '주기', '마감', '산출물', '제목', '조항', '근거',
    '방법', '목록', '이름', '연락처', '금액', '종류', '건수', '순번', '단계', '대상',
    '성명', '소속', '직위', '현황', '세부',
  ];

  //: 표에 머리말 행이 없을 때 붙이는 기본 머리말(칸 수별).
  const SYNTHETIC_HEADERS = {
    1: ['내용'],
    2: ['구분', '내용'],
    3: ['구분', '항목', '내용'],
    4: ['구분', '항목', '담당', '내용'],
  };

  //: 항목 '신호'로는 잘 안 잡히지만 현장 인수인계서에 자주 나오는 낱말 → 담을 항목.
  //: 신호(DIMENSIONS)와 분리해 둔 이유: 신호는 빈틈 점검 비율 계산에도 쓰이므로,
  //: 여기에 낱말을 더하면 문서 완성도 점수가 같이 흔들린다. 이 힌트는 내보낼 때
  //: "어느 항목에 담을까"를 정하는 데만 쓴다.
  const FIELD_HINTS = [
    ['routine', ['자재|소모품|공기구|계측기|비품|불출', '공구\\s*(실|관리|반납)']],
    ['exception', ['안전|단전|위험|접지|보호구', '사고\\s*예방|주의\\s*사항|작업\\s*전\\s*확인']],
  ];

  function squash(text) {
    return String(text == null ? '' : text).replace(/\s+/g, '');
  }

  function isTableRow(line) {
    return line.replace(/^\s+/, '').charAt(0) === '|';
  }

  /** `| a | b |` → ['a', 'b'] (양끝 파이프는 버린다). */
  function cells(line) {
    return line.trim().replace(/^\|+|\|+$/g, '').split('|').map((cell) => cell.trim());
  }

  /** 머리말 행의 첫 칸이 문서 정보 항목이면 그 키를 돌려준다. */
  function metaKey(label) {
    return META_ROW_KEYS[squash(label).replace(/\//g, '')] || '';
  }

  /** 결재란·서명란·문서 머리말처럼 '내용'이 아닌 표 행인지. */
  function isFormRow(row) {
    if (row.some((cell) => test(SIGNATURE_RE, cell))) return true;
    if (!row.some((cell) => cell)) return true;
    const first = squash(row[0]);
    if (!first) return false;
    if (metaKey(row[0])) return true;
    if (['파일명', '문서번호', '작성자', '작성일', '근무교대']
      .some((key) => first.indexOf(squash(key)) === 0)) return true;
    const approval = row.filter((cell) => APPROVAL_WORDS.indexOf(squash(cell)) !== -1).length;
    return approval >= 2;
  }

  /** 초안의 머리말 행·`- 인계자: …` 줄에서 문서 정보를 읽는다(비어 있을 때만 쓴다). */
  function formMeta(lines) {
    const found = {};
    const usable = (value) => value && ['(미정)', '(미입력)', '-'].indexOf(value) === -1;
    lines.forEach((raw) => {
      const line = String(raw == null ? '' : raw).trim();
      if (!line) return;
      if (isTableRow(line)) {
        const row = cells(line);
        const key = row.length ? metaKey(row[0]) : '';
        if (key && row.length > 1) {
          const value = row[1].trim();
          if (usable(value) && !(key in found)) found[key] = value;
        }
        return;
      }
      const match = line.match(/^[-•·]?\s*(인계자|인수자|소속|부서\s*\/\s*직무|직무|인수인계\s*기간)\s*[:：]\s*(.+)$/);
      if (match) {
        const key = metaKey(match[1]);
        const value = match[2].trim();
        if (key && usable(value) && !(key in found)) found[key] = value;
      }
    });
    return found;
  }

  /** 표의 첫 행이 머리말인지(값 행이면 기본 머리말을 새로 붙인다). */
  function looksLikeHeader(row) {
    const filled = row.filter((cell) => cell);
    if (filled.length < 2) return false;

    function headerish(cell) {
      const text = String(cell).trim();
      if (!text || text.length > 20) return false;
      if (test('(다|요|함|음|것|바람|예정|요망)$', text)) return false;
      const squashed = squash(text);
      return HEADER_WORDS.some((word) => squashed.indexOf(word) !== -1);
    }

    const hits = filled.filter(headerish).length;
    return hits >= Math.max(2, Math.trunc((filled.length + 1) / 2));
  }

  function syntheticHeader(width) {
    if (SYNTHETIC_HEADERS[width]) return SYNTHETIC_HEADERS[width].slice();
    const header = ['구분'];
    for (let number = 2; number < width; number += 1) header.push('항목 ' + number);
    header.push('내용');
    return header;
  }

  /** 초안을 ['table', [행…]] / ['line', 한 줄] 조각으로 나눈다(순서 유지). */
  function segments(draft) {
    const out = [];
    String(draft || '').split('\n').forEach((raw) => {
      const line = raw.trim();
      if (!line) return;
      if (isTableRow(line)) {
        if (out.length && out[out.length - 1][0] === 'table') out[out.length - 1][1].push(line);
        else out.push(['table', [line]]);
      } else {
        out.push(['line', line]);
      }
    });
    return out;
  }

  /** 연속된 표 행을 표 단위로 자른다(칸 수가 바뀌거나 서식 행이 끼면 끊는다). */
  function splitBlocks(rows) {
    const blocks = [];
    let current = [];
    rows.forEach((row) => {
      if (isFormRow(row)) {
        if (current.length) { blocks.push(current); current = []; }
        return;
      }
      if (current.length && row.length !== current[0].length) {
        blocks.push(current);
        current = [];
      }
      current.push(row);
    });
    if (current.length) blocks.push(current);
    return blocks;
  }

  /** 한 줄이 각 표준 항목에 얼마나 가까운지(신호 일치 + 항목 이름 낱말 가산). */
  function dimensionScores(line, dims) {
    const scores = {};
    dims.forEach((dim) => {
      let score = 0;
      dim.signals.forEach((signal) => {
        if (signal.patterns.some((pattern) => firstMatch(pattern, line, 'i'))) score += 1;
      });
      dim.label.split('·').forEach((part) => {
        const trimmed = part.trim();
        if (trimmed.length >= 2 && line.indexOf(trimmed) !== -1) score += 2;
      });
      if (score) scores[dim.key] = score;
    });
    return scores;
  }

  /** 점수가 가장 높은 항목. 같은 점수면 표준 항목 순서가 앞선 쪽을 쓴다. */
  function bestDimension(scores, dims) {
    let best = '';
    let bestScore = 0;
    dims.forEach((dim) => {
      const score = scores[dim.key] || 0;
      if (score > bestScore) { best = dim.key; bestScore = score; }
    });
    return [best, bestScore];
  }

  /** 현장 업무 낱말이 있으면 그 낱말에 어울리는 항목을 돌려준다(없으면 빈 문자열). */
  function fieldDimension(text) {
    for (const [key, patterns] of FIELD_HINTS) {
      if (patterns.some((pattern) => test(pattern, text, 'i'))) return key;
    }
    return '';
  }

  /* ================================================================== */
  /* 5) 내보내기 (app/export.py)                                        */
  /* ================================================================== */

  const EXPORT_META_LINE_RE = '^-?\\s*(인계자|인수자|소속|부서\\s*/\\s*직무|직무|작성일|인수인계\\s*기간|파일명)\\s*[:：]';

  const HEADING_HINTS = [
    ['인수인계 후', 'support'], ['지원', 'support'],
    ['검증', 'verify'], ['확인 방법', 'verify'], ['점검', 'verify'],
    ['보고', 'reporting'], ['승인', 'reporting'], ['결재', 'reporting'],
    ['예산', 'budget'], ['정산', 'budget'], ['계약', 'budget'],
    ['문서', 'documents'], ['자료', 'documents'], ['파일', 'documents'],
    ['현안', 'pending'], ['미결', 'pending'], ['진행', 'pending'],
    ['규정', 'rules'], ['약관', 'rules'], ['법규', 'rules'],
    ['시스템', 'systems'], ['계정', 'systems'], ['권한', 'systems'],
    ['연락처', 'contacts'], ['협력', 'contacts'], ['유관', 'contacts'],
    ['예외', 'exception'], ['돌발', 'exception'], ['민원', 'exception'],
    ['정기', 'routine'], ['일상', 'routine'], ['반복', 'routine'],
    ['업무 개요', 'scope'], ['담당 업무', 'scope'], ['개요', 'scope'],
  ];

  //: 초안에 이렇게 적힌 줄은 '업무 서술'로 보아 업무 개요로 보낸다.
  const SCOPE_FALLBACK_RE = '(접수|처리|담당|관리|등록|회신|안내|작성|보고|검토)';

  const NUMBERED_HEADING_RE = /^\d+[).]\s+(?=\S)/;

  //: 표 칸 안에서 글머리 기호가 이어질 때 줄을 나누는 표시
  const BULLET_SPLIT_RE = /\s*•\s*/g;

  function headingDimension(line) {
    const heading = line.replace(/^#+/, '').trim();
    for (const [needle, key] of HEADING_HINTS) {
      if (heading.indexOf(needle) !== -1) return key;
    }
    return null;
  }

  function isHeading(line) {
    return line.startsWith('#')
      || NUMBERED_HEADING_RE.test(line)
      || test('^[□■○●▸▶]\\s*\\S', line);
  }

  /** 한 줄짜리 문장으로 다듬는다(표 칸 안에서 줄바꿈이 표 문법을 깨지 않게). */
  function clean(value) {
    return String(value == null ? '' : value).replace(/\s+/g, ' ').trim();
  }

  /**
   * 표 한 칸에 넣을 문자열로 다듬는다.
   * - `|`는 표 칸 구분자와 겹치므로 `/`로 바꾼다.
   * - 줄바꿈과 이어 붙은 글머리 기호(`• …• …`)는 `<br>`로 바꿔 한 칸 안에서 줄을 나눈다.
   */
  function cell(value, multiline) {
    let text = String(value == null ? '' : value).trim();
    if (multiline === false) {
      text = clean(text);
    } else {
      text = text.replace(/\r\n/g, '\n');
      text = text.replace(/\n+/g, '<br>');
      text = text.replace(BULLET_SPLIT_RE, '<br>• ');
      text = text.replace(/^(<br>)+/, '');
      text = text.replace(/[ \t]+/g, ' ');
    }
    return text.replace(/\|/g, '/');
  }

  /** 초안을 항목별 항목 목록으로 나눈다. → {assigned, unassigned} */
  function classify(draft, dims) {
    const assigned = {};
    dims.forEach((dim) => { assigned[dim.key] = []; });
    const unassigned = [];
    let current = null;
    let caption = null;

    function push(key, item) {
      const bucket = (key && assigned[key]) ? assigned[key] : unassigned;
      if (caption) {
        bucket.push({ kind: 'caption', text: caption });
        caption = null;
      }
      bucket.push(item);
    }

    segments(draft).forEach(([kind, payload]) => {
      if (kind === 'table') {
        splitBlocks(payload.map(cells)).forEach((block) => {
          const scores = {};
          block.forEach((row) => {
            const rowText = row.filter((entry) => entry).join(' | ');
            const rowScores = dimensionScores(rowText, dims);
            Object.keys(rowScores).forEach((key) => {
              scores[key] = (scores[key] || 0) + rowScores[key];
            });
          });
          let [key, score] = bestDimension(scores, dims);
          if (score <= 1) {
            const allText = [];
            block.forEach((row) => row.forEach((entry) => { if (entry) allText.push(entry); }));
            key = fieldDimension(allText.join(' | ')) || key;
          }
          if (current) key = current;
          const widest = Math.max.apply(null, block.map((row) => row.length));
          if (widest === 1) {
            // 한 칸짜리 표는 표로 그리지 않고 본문 줄로 옮긴다(칸 하나짜리 표는 읽기만 나쁘다).
            block.forEach((row) => push(key, { kind: 'text', text: row[0] }));
            return;
          }
          push(key, { kind: 'table', rows: block, has_header: looksLikeHeader(block[0]) });
        });
        return;
      }

      const line = payload;
      if (isHeading(line)) {
        const hint = headingDimension(line);
        current = hint;
        if (!hint && NUMBERED_HEADING_RE.test(line)) {
          // 항목을 정하지 못한 절 제목은 버리지 않고 다음 표·문장의 제목으로 붙인다.
          const title = line.replace(NUMBERED_HEADING_RE, ' ').trim();
          caption = title || null;
        }
        return;
      }
      if (line.toUpperCase().indexOf('TODO') === 0 || test(EXPORT_META_LINE_RE, line)) return;

      const text = line.replace(/^[-•·]\s*/, '');
      let key;
      if (current) {
        key = current;
      } else {
        let score;
        [key, score] = bestDimension(dimensionScores(text, dims), dims);
        if (score <= 1) key = fieldDimension(text) || key;
        if (!key && test(SCOPE_FALLBACK_RE, text)) key = 'scope';
      }
      push(key, { kind: 'text', text });
    });

    return { assigned, unassigned };
  }

  /** 표 한 덩어리를 마크다운 표 줄로 만든다(머리말 행 + 구분선 + 값 행). */
  function tableLines(block) {
    const rows = block.rows;
    const width = Math.max.apply(null, rows.map((row) => row.length));
    let header;
    let body;
    if (block.has_header) {
      header = rows[0];
      body = rows.slice(1);
    } else {
      header = syntheticHeader(width);
      body = rows;
    }

    const lines = ['| ' + header.map((entry) => cell(entry)).join(' | ') + ' |'];
    const divider = [];
    for (let i = 0; i < width; i += 1) divider.push('---');
    lines.push('| ' + divider.join(' | ') + ' |');
    body.forEach((row) => {
      const padded = row.slice();
      while (padded.length < width) padded.push('');
      lines.push('| ' + padded.map((entry) => cell(entry)).join(' | ') + ' |');
    });
    return lines;
  }

  /** 본문 줄들을 `| 순번 | 내용 |` 표로 만든다(줄글 대신 표로 훑어 읽게). */
  function textTable(texts, start) {
    const first = start || 1;
    const lines = ['| 순번 | 내용 |', '| --- | --- |'];
    texts.forEach((text, offset) => {
      lines.push('| ' + (first + offset) + ' | ' + cell(text) + ' |');
    });
    return lines;
  }

  /** 한 항목의 내용(제목·표·본문)을 마크다운으로 낸다. 덩어리마다 빈 줄 하나. */
  function renderItems(markdown, items) {
    let buffer = [];
    let number = 1;

    function flushText() {
      if (!buffer.length) return;
      markdown.push.apply(markdown, textTable(buffer, number));
      markdown.push('');
      number += buffer.length;
      buffer = [];
    }

    items.forEach((item) => {
      if (item.kind === 'text') {
        buffer.push(item.text);
        return;
      }
      flushText();
      if (item.kind === 'caption') {
        markdown.push('**' + clean(item.text) + '**');
        markdown.push('');
      } else if (item.kind === 'table') {
        markdown.push.apply(markdown, tableLines(item));
        markdown.push('');
      }
    });
    flushText();

    if (!markdown.length || markdown[markdown.length - 1] !== '') markdown.push('');
  }

  /** 같은 답이 달린 질문끼리 묶는다(답은 한 번만 적고, 질문은 한 칸에 모은다). */
  function groupAnswers(questions) {
    const groups = [];
    const index = {};
    questions.forEach((question) => {
      const answer = String((question && question.answer) || '').trim();
      if (!clean(answer)) return;
      // 묶는 기준은 공백을 접은 문장, 실제로 적는 값은 줄바꿈을 살린 원문
      const key = clean(answer).toLowerCase();
      if (key in index) groups[index[key]][1].push(question);
      else { index[key] = groups.length; groups.push([answer, [question]]); }
    });
    return groups;
  }

  /** 질문·답변을 `| 확인 항목 | 답변 |` 표로 낸다. */
  function renderAnswers(markdown, questions) {
    if (!questions.length) return;
    markdown.push('**추가 확인한 내용**');
    markdown.push('');
    markdown.push('| 확인 항목 | 답변 |');
    markdown.push('| --- | --- |');
    groupAnswers(questions).forEach(([answer, group]) => {
      let asked;
      if (group.length === 1) asked = cell(group[0].question);
      // 같은 답이 달린 질문은 한 칸에 모아 답을 한 번만 적는다.
      else asked = group.map((question) => '· ' + cell(question.question)).join('<br>');
      markdown.push('| ' + asked + ' | ' + cell(answer) + ' |');
    });
    markdown.push('');
  }

  function renderOpenQuestions(markdown, questions) {
    if (!questions.length) return;
    markdown.push('**확인 필요**');
    markdown.push('');
    markdown.push('| 확인할 질문 | 왜 필요한가 |');
    markdown.push('| --- | --- |');
    questions.forEach((question) => {
      markdown.push('| ' + cell(question.question) + ' | ' + cell(question.why) + ' |');
    });
    markdown.push('');
  }

  function nowStamp(now) {
    if (now) return now;
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate())
      + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  /**
   * 비율(0~1)을 정수 % 로 바꾼다. 2단계 요약 스트립(app.js `pct`)과 같은 반올림 규칙이다.
   * Math.trunc 로 자르면 0.29 가 28% 로 내려가 화면(29%)과 문서가 1%p 어긋난다.
   */
  function pct(ratio) {
    return Math.round((Number(ratio) || 0) * 100);
  }

  /**
   * 정리된 인수인계서(마크다운)와 일반 텍스트를 만든다.
   * chk 는 data/checklist.json (표준 12항목 정의), termsResult 는 3단계 결과 또는 null.
   */
  CORE.buildExport = function buildExport(meta, draft, analysis, termsResult, options) {
    const opts = options || {};
    const chk = opts.checklist;
    const dims = chk.dimensions;
    const questions = (analysis && analysis.questions) || [];
    const now = nowStamp(opts.now);
    const imageNote = String(opts.image_note || '').trim();
    const imageCount = Number(opts.image_count || 0) || 0;

    const m = {};
    Object.keys(meta || {}).forEach((key) => { m[key] = meta[key]; });

    // 화면에서 비워 둔 문서 정보는 초안 머리말(인계자·소속·기간 …)에서 채운다.
    const derived = formMeta(String(draft || '').split('\n'));
    ['author', 'successor', 'team', 'period'].forEach((key) => {
      if (!String(m[key] || '').trim() && derived[key]) m[key] = derived[key];
    });

    const { assigned, unassigned } = classify(draft || '', dims);

    const md = [];
    md.push('# 인수인계서 — ' + (m.team || '업무 인수인계'));
    md.push('');
    md.push('| 항목 | 내용 |');
    md.push('| --- | --- |');
    [['인계자', 'author'], ['인수자', 'successor'], ['부서·직무', 'team'],
      ['인수인계 기간', 'period'], ['작성 기준', 'base']]
      .forEach(([label, key]) => {
        let value = clean(m[key]);
        // 비워 둔 칸은 빈칸으로 두지 않는다('인수인계 기간'이 비어 보이던 문제).
        if (!value) value = key === 'successor' ? '(미정)' : '(미입력)';
        md.push('| ' + label + ' | ' + cell(value, false) + ' |');
      });
    md.push('| 문서 생성 | ' + now + ' · 인수인계서 AI 프로토타입(가상 데모) |');
    md.push('');

    const summary = (analysis && analysis.summary) || {};
    const stats = (analysis && analysis.stats) || {};
    md.push('## 문서 완성도 요약');
    md.push('');
    md.push('| 구분 | 값 |');
    md.push('| --- | --- |');
    md.push('| 초안 기준 커버리지 | **' + pct(summary.draft_score) + '%** |');
    md.push('| 답변 반영 커버리지 | **' + pct(summary.effective_score) + '%** |');
    md.push('| 항목 점검 | 충실 ' + (summary.covered || 0) + '개 · 일부 ' + (summary.partial || 0)
      + '개 · 비어 있음 ' + (summary.missing || 0) + '개 (총 ' + (summary.dimensions || 12) + '개) |');
    md.push('| 질문 진행 | ' + (stats.total || 0) + '개 중 답변 ' + (stats.answered || 0)
      + '개 · 건너뜀 ' + (stats.skipped || 0) + '개 · 미답변 ' + (stats.unanswered || 0) + '개 |');
    md.push('');

    if (imageCount || imageNote) {
      md.push('## 그림 속 내용 보완');
      md.push('');
      md.push('| 구분 | 내용 |');
      md.push('| --- | --- |');
      if (imageCount) {
        md.push('| 감지된 그림 | 문서에서 그림 ' + imageCount + '장이 감지되었습니다. |');
      }
      if (imageNote) {
        md.push('| 인계자 확인 | 그림 속 표기·글자는 자동으로 읽지 않았고, 인계자가 확인해 적었습니다. |');
        md.push('| 보완 메모 | ' + cell(imageNote) + ' |');
      } else {
        md.push('| 보완 메모 | 그림 속 내용은 아직 보완되지 않았습니다. 후임자가 직접 확인해야 합니다. |');
      }
      md.push('');
    }

    dims.forEach((dim, index) => {
      md.push('## ' + (index + 1) + '. ' + dim.label);
      md.push('');
      const items = assigned[dim.key] || [];
      if (items.length) renderItems(md, items);
      else { md.push('- (초안에 해당 항목이 없습니다)'); md.push(''); }

      renderAnswers(md, questions.filter((q) => q.dimension === dim.key && q.status === 'answered'));
      renderOpenQuestions(md, questions.filter((q) => q.dimension === dim.key && q.status === 'unanswered'));
    });

    const pending = questions.filter((q) => q.status === 'unanswered');
    md.push('## 아직 답하지 못한 질문 목록');
    md.push('');
    if (pending.length) {
      md.push('후임자가 첫 주에 직접 확인해야 할 항목입니다.');
      md.push('');
      md.push('| # | 항목 | 질문 | 왜 필요한가 |');
      md.push('| --- | --- | --- | --- |');
      pending.forEach((q, index) => {
        md.push('| ' + (index + 1) + ' | ' + cell(q.dimension_label) + ' | ' + cell(q.question)
          + ' | ' + cell(q.why) + ' |');
      });
    } else {
      md.push('없습니다. 모든 질문에 답변이 등록되었습니다.');
    }
    md.push('');

    if (termsResult && termsResult.matches && termsResult.matches.length) {
      md.push('## 검토한 근거 규정');
      md.push('');
      const reg = termsResult.regulation || {};
      md.push('- 규정: ' + (reg.name || '') + (reg.version_label ? ' (' + reg.version_label + ')' : ''));
      if (reg.source_url) md.push('- 출처: ' + reg.source_url);
      md.push('');
      md.push('| 인수인계 문장 | 근거 후보 조문 | 위치 | 신뢰도 |');
      md.push('| --- | --- | --- | --- |');
      termsResult.matches.forEach((item) => {
        const primary = item.primary;
        md.push('| ' + cell(item.sentence) + ' | ' + primary.article_no + ' ' + primary.title
          + ' | ' + primary.printed_page + '쪽 | ' + primary.confidence + ' |');
      });
      md.push('');
      md.push('> ' + (reg.disclaimer || termsResult.disclaimer || ''));
      md.push('');
    }

    if (unassigned.length) {
      md.push('## 부록 A. 초안 원문 중 항목을 정하지 못한 문장');
      md.push('');
      renderItems(md, unassigned);
    }

    md.push('## 부록 B. 초안 원문 (가공 없이 보존)');
    md.push('');
    md.push('```');
    md.push(String(draft || '').trim());
    md.push('```');
    md.push('');
    md.push('---');
    md.push('생성: ' + now + ' · 인수인계서 AI 프로토타입 (공개 자료·가상 데이터로만 작성)');

    const markdown = md.join('\n');
    return {
      markdown,
      text: toPlain(markdown),
      filename: exportFilename(m),
    };
  };

  function toPlain(markdown) {
    const out = [];
    String(markdown).split('\n').forEach((line) => {
      if (line.startsWith('```')) return;
      if (line.startsWith('#')) {
        const text = line.replace(/^#+/, '').trim();
        out.push(text);
        out.push('-'.repeat(Math.min(text.length, 40)));
        return;
      }
      if (line.startsWith('|')) {
        const cellsOut = line.replace(/^\||\|$/g, '').split('|').map((entry) => entry.trim());
        if (cellsOut.join('').split('').every((ch) => ch === '-')) return;
        out.push(cellsOut.join('  '));
        return;
      }
      out.push(line.replace(/\*\*/g, '').replace(/> /g, '').replace(/<br>/g, ' / '));
    });
    return out.join('\n').trim() + '\n';
  }

  function exportFilename(meta) {
    const team = (meta || {}).team || '인수인계서';
    const safe = team.replace(/[^0-9A-Za-z가-힣]+/g, '_').replace(/^_+|_+$/g, '') || '인수인계서';
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return safe + '_인수인계서_' + d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate());
  }

  /* ================================================================== */
  /* 6) 파일 읽기 (.docx · .hwpx · .md · .txt)                          */
  /* ================================================================== */

  const IMAGE_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tif', '.tiff',
    '.webp', '.svg', '.emf', '.wmf'];

  function decodeEntities(text) {
    return String(text)
      .replace(/&lt;/g, '<').replace(/&gt;/g, '>')
      .replace(/&quot;/g, '"').replace(/&apos;/g, "'")
      .replace(/&#x([0-9a-fA-F]+);/g, (m, hex) => String.fromCodePoint(parseInt(hex, 16)))
      .replace(/&#(\d+);/g, (m, dec) => String.fromCodePoint(parseInt(dec, 10)))
      .replace(/&amp;/g, '&');
  }

  function normalizeText(text) {
    return String(text)
      .replace(/\r\n/g, '\n').replace(/\r/g, '\n')
      .replace(/\u00a0/g, ' ').replace(/\u200b/g, '')
      .split('\n').map((line) => line.replace(/[ \t]+$/, '')).join('\n')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
  }

  async function unzip(buffer) {
    const view = new DataView(buffer);
    const bytes = new Uint8Array(buffer);
    let eocd = -1;
    const floor = Math.max(0, bytes.length - 66000);
    for (let i = bytes.length - 22; i >= floor; i -= 1) {
      if (view.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
    }
    if (eocd < 0) throw new Error('압축 구조를 찾지 못했습니다(문서가 손상되었을 수 있습니다).');
    const count = view.getUint16(eocd + 10, true);
    const start = view.getUint32(eocd + 16, true);
    const entries = new Map();
    let p = start;
    for (let i = 0; i < count; i += 1) {
      if (p + 46 > bytes.length || view.getUint32(p, true) !== 0x02014b50) break;
      const method = view.getUint16(p + 10, true);
      const compSize = view.getUint32(p + 20, true);
      const nameLen = view.getUint16(p + 28, true);
      const extraLen = view.getUint16(p + 30, true);
      const commentLen = view.getUint16(p + 32, true);
      const localOffset = view.getUint32(p + 42, true);
      const name = new TextDecoder('utf-8').decode(bytes.subarray(p + 46, p + 46 + nameLen));
      entries.set(name, { method, compSize, localOffset });
      p += 46 + nameLen + extraLen + commentLen;
    }
    return {
      names: Array.from(entries.keys()),
      has: (name) => entries.has(name),
      async read(name) {
        const entry = entries.get(name);
        if (!entry) throw new Error('문서 안에서 ' + name + ' 을(를) 찾지 못했습니다.');
        const local = entry.localOffset;
        const nameLen = view.getUint16(local + 26, true);
        const extraLen = view.getUint16(local + 28, true);
        const dataStart = local + 30 + nameLen + extraLen;
        const data = bytes.subarray(dataStart, dataStart + entry.compSize);
        if (entry.method === 0) return new TextDecoder('utf-8').decode(data);
        if (entry.method !== 8) throw new Error('지원하지 않는 압축 방식입니다.');
        if (typeof DecompressionStream === 'undefined') {
          throw new Error('이 브라우저는 압축 해제를 지원하지 않습니다. 최신 브라우저로 열어 주세요.');
        }
        const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
        return new TextDecoder('utf-8').decode(await new Response(stream).arrayBuffer());
      },
    };
  }

  /** 정규식의 첫 번째 캡처 그룹들을 모두 모아 이어 붙인다(태그는 버린다). */
  function collectText(block, pattern) {
    const rx = new RegExp(pattern.source, pattern.flags.indexOf('g') === -1 ? pattern.flags + 'g' : pattern.flags);
    const parts = [];
    let found;
    while ((found = rx.exec(block)) !== null) {
      parts.push(found[1] == null ? '' : found[1]);
      if (found.index === rx.lastIndex) rx.lastIndex += 1;
    }
    return parts.join('');
  }

  /** 워드 제목 스타일이면 마크다운 제목으로 바꿔 섹션 구조를 살린다(서버 파서와 같은 규칙). */
  function headingPrefix(styleName) {
    const style = String(styleName || '').trim();
    if (!style) return '';
    const lower = style.toLowerCase();
    if (lower.indexOf('title') !== -1) return '# ';
    if (lower.indexOf('heading') === -1) return '';
    const digit = lower.match(/(\d)/);
    const level = digit ? Math.min(3, Math.max(1, parseInt(digit[1], 10))) : 2;
    return '#'.repeat(level) + ' ';
  }

  /**
   * XML(워드·한글 문서)에서 문단은 줄로, 표는 '| 셀 | 셀 |' 행으로 펼친다.
   * 태그만 걷어내고 값은 그대로 둔다(서버 파서와 같은 방침: 읽지 못한 것은 경고로 알린다).
   */
  function documentLines(xml, spec) {
    const tables = [];
    const withoutTables = xml.replace(spec.table, (block) => {
      const rows = [];
      const rowPattern = new RegExp(spec.row.source, 'g');
      let row;
      while ((row = rowPattern.exec(block)) !== null) {
        const cells = [];
        const cellPattern = new RegExp(spec.cell.source, 'g');
        let cell;
        while ((cell = cellPattern.exec(row[0])) !== null) {
          const parts = [];
          const paraPattern = new RegExp(spec.para.source, 'g');
          let para;
          while ((para = paraPattern.exec(cell[0])) !== null) {
            parts.push(collectText(para[0], spec.text));
          }
          cells.push(decodeEntities(parts.join(' ')).replace(/\s+/g, ' ').trim());
        }
        if (cells.some((value) => value)) rows.push('| ' + cells.join(' | ') + ' |');
      }
      tables.push(rows);
      return '\u0000';
    });

    const lines = [];
    const chunks = withoutTables.split('\u0000');
    chunks.forEach((chunk, index) => {
      const paraPattern = new RegExp(spec.para.source, 'g');
      let para;
      while ((para = paraPattern.exec(chunk)) !== null) {
        const text = decodeEntities(collectText(para[0], spec.text)).trim();
        if (!text) continue;
        const style = (para[0].match(spec.style) || [])[1];
        lines.push(style ? headingPrefix(style) + text : text);
      }
      if (index < chunks.length - 1 && tables[index]) lines.push(...tables[index]);
    });
    return lines;
  }

  const DOCX_SPEC = {
    table: /<w:tbl[ >][\s\S]*?<\/w:tbl>/g,
    row: /<w:tr[ >][\s\S]*?<\/w:tr>/g,
    cell: /<w:tc[ >][\s\S]*?<\/w:tc>/g,
    para: /<w:p[ >][\s\S]*?<\/w:p>/g,
    text: /<w:t(?:\s[^>]*)?>([\s\S]*?)<\/w:t>/g,
    style: /<w:pStyle w:val="([^"]+)"\s*\/>/,
  };

  const HWPX_SPEC = {
    table: /<hp:tbl[ >][\s\S]*?<\/hp:tbl>/g,
    row: /<hp:tr[ >][\s\S]*?<\/hp:tr>/g,
    cell: /<hp:tc[ >][\s\S]*?<\/hp:tc>/g,
    para: /<hp:p[ >][\s\S]*?<\/hp:p>/g,
    text: /<hp:t(?:\s[^>]*)?>([\s\S]*?)<\/hp:t>/g,
    style: /$^/,
  };

  function paragraphsFromXml(xml, spec) {
    return documentLines(xml, spec || DOCX_SPEC);
  }

  /** 파일을 읽어 화면 1단계가 쓰는 모양(kind·text·image_count·warnings)으로 돌려준다. */
  CORE.parseFile = async function parseFile(file) {
    const name = file.name || '붙여넣은 텍스트';
    const ext = name.indexOf('.') !== -1 ? '.' + name.split('.').pop().toLowerCase() : '';
    const buffer = await file.arrayBuffer();
    const head = new Uint8Array(buffer.slice(0, 8));

    if (head[0] === 0x25 && head[1] === 0x50 && head[2] === 0x44 && head[3] === 0x46) {
      throw new Error('정적 시연 버전에서는 PDF의 글자를 읽지 못합니다. .docx · .hwpx · .md · .txt 파일로 올려 주세요.');
    }
    if (head[0] === 0x50 && head[1] === 0x4b) {
      const zip = await unzip(buffer);
      const names = zip.names;
      if (names.indexOf('word/document.xml') !== -1) {
        const xml = await zip.read('word/document.xml');
        const text = normalizeText(paragraphsFromXml(xml, DOCX_SPEC).join('\n'));
        const imageCount = names.filter((entry) =>
          entry.startsWith('word/media/') && IMAGE_EXTENSIONS.some((imageExt) => entry.toLowerCase().endsWith(imageExt))).length;
        const warnings = [];
        if (imageCount) {
          warnings.push('그림 ' + imageCount + '장은 글자로 읽지 않았습니다. 그림 속 표기는 2단계에서 직접 보완할 수 있습니다.');
        }
        if (!text) throw new Error('docx에서 텍스트를 찾지 못했습니다. 내용이 이미지로만 들어 있지 않은지 확인해 주세요.');
        return makeParsed(name, 'docx', text, warnings, imageCount, {});
      }
      const sections = names.filter((entry) => /^Contents\/section\d+\.xml$/.test(entry)).sort();
      if (sections.length) {
        const lines = [];
        for (const section of sections) {
          const xml = await zip.read(section);
          lines.push(...paragraphsFromXml(xml, HWPX_SPEC));
        }
        const text = normalizeText(lines.join('\n'));
        const imageCount = names.filter((entry) =>
          entry.startsWith('BinData/') && IMAGE_EXTENSIONS.some((imageExt) => entry.toLowerCase().endsWith(imageExt))).length;
        const warnings = [];
        if (imageCount) {
          warnings.push('그림 ' + imageCount + '장은 글자로 읽지 않았습니다. 그림 속 표기는 2단계에서 직접 보완할 수 있습니다.');
        } else if (names.some((entry) => entry.startsWith('BinData/'))) {
          warnings.push('hwpx에 포함된 개체는 텍스트로 읽지 않았습니다.');
        }
        if (!text) throw new Error('hwpx에서 텍스트를 찾지 못했습니다. 내용이 표·이미지로만 되어 있는지 확인해 주세요.');
        return makeParsed(name, 'hwpx', text, warnings, imageCount, { sections: sections.length });
      }
      throw new Error('docx도 hwpx도 아닌 압축 파일입니다. 지원 형식(.docx/.hwpx/.md/.txt)인지 확인해 주세요.');
    }
    if (ext === '.hwp' || (head[0] === 0x48 && head[1] === 0x57 && head[2] === 0x50)) {
      throw new Error('한글 5.0(.hwp) 파일은 정적 시연 버전에서 읽지 못합니다. .hwpx로 저장해 올려 주세요.');
    }
    const text = normalizeText(new TextDecoder('utf-8').decode(buffer));
    return makeParsed(name, 'text', text, [], 0, {});
  };

  function makeParsed(filename, kind, text, warnings, imageCount, meta) {
    return {
      filename,
      kind,
      text,
      pages: [],
      page_count: 0,
      warnings,
      meta: meta || {},
      image_count: imageCount,
      char_count: text.length,
      line_count: text ? text.split('\n').length : 0,
    };
  }

  global.DEMO_CORE = CORE;
})(window);
