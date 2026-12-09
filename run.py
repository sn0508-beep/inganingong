"""로컬 실행 진입점: python run.py  → http://127.0.0.1:8000

같은 폴더(또는 실행 위치)에 `.env`가 있으면 앱을 만들기 전에 자동으로 읽는다.
이미 export 된 환경변수가 있으면 그 값이 우선한다. (`app/env_loader.py`)
"""

import os

from app.env_loader import load_env

# 앱이 설정을 읽기 전에 .env를 먼저 올린다(새 의존성 없이 자체 로더 사용).
_load_env = load_env()

from app.server import create_app  # noqa: E402 - .env를 올린 뒤에 불러와야 한다

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    if _load_env.get("path"):
        print(f"  .env 불러옴: {_load_env['path']} "
              f"({_load_env['applied']}개 적용 / 이미 설정된 값은 유지)")
    print(f"\n  인수인계서 AI 프로토타입  →  http://{host}:{port}\n")
    app.run(host=host, port=port, debug=False)
