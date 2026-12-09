"""`.env` 자동 로드 (의존성 없이 직접 구현).

폐쇄망 반입 부담을 줄이려고 `python-dotenv`를 쓰지 않는다. 필요한 만큼만 처리한다.
- `KEY=VALUE` 한 줄에 하나
- `#`으로 시작하는 주석 줄, 빈 줄은 건너뛴다
- 값이 따옴표로 감싸져 있으면 따옴표를 벗긴다(작은따옴표·큰따옴표 모두)
- `export KEY=VALUE` 형태도 받는다
- **이미 설정된 환경변수는 덮어쓰지 않는다**(`os.environ.setdefault`).
  운영 서버에서 `export`로 준 값이 `.env`보다 우선한다.

`run.py`가 앱을 만들기 전에 `load_env()`를 부른다. `.env`가 없으면 조용히 넘어간다.
"""

from __future__ import annotations

import os
from pathlib import Path

DOTENV_NAME = ".env"


def parse_env_text(text: str) -> dict:
    """`.env` 내용을 dict로 해석한다(값은 문자열, 따옴표 제거)."""
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        else:
            # 값 뒤에 붙은 주석(`KEY=value   # 설명`)만 떼어 낸다.
            # 따옴표로 감싸지 않은 값 안의 `#`도 주석으로 본다(일반적인 .env 규칙).
            cut = value.find("#")
            if cut >= 0:
                value = value[:cut].rstrip()
        values[key] = value
    return values


def load_env(path: str | os.PathLike | None = None, *, override: bool = False) -> dict:
    """`.env`를 읽어 환경변수로 올린다. 이미 있는 값은 그대로 둔다.

    path를 주지 않으면 현재 폴더의 `.env`, 없으면 이 저장소 루트의 `.env`를 본다.
    돌려주는 값은 (파일 이름 -> 실제로 새로 설정한 키 개수) 형태의 요약 dict다.
    """
    candidates = []
    if path is not None:
        candidates.append(Path(path))
    else:
        candidates.append(Path.cwd() / DOTENV_NAME)
        root = Path(__file__).resolve().parent.parent / DOTENV_NAME
        if root not in candidates:
            candidates.append(root)

    for candidate in candidates:
        try:
            text = candidate.read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError, PermissionError, UnicodeDecodeError):
            continue
        values = parse_env_text(text)
        applied = 0
        for key, value in values.items():
            if override:
                os.environ[key] = value
                applied += 1
            elif key not in os.environ:
                os.environ[key] = value
                applied += 1
        return {"path": str(candidate), "keys": len(values), "applied": applied}
    return {"path": "", "keys": 0, "applied": 0}
