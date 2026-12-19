"""DB 연결과 공통 오류 정의."""
import os
import time

import psycopg
from psycopg import errors
from psycopg.rows import dict_row


def _load_dotenv() -> None:
    """현재 폴더나 저장소 최상위 폴더의 .env 파일을 읽어 환경변수로 등록한다.
    이미 설정된 환경변수는 덮어쓰지 않는다. (추가 라이브러리 없이 KEY=VALUE 형식만 지원)"""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(os.getcwd(), ".env"), os.path.join(here, "..", "..", ".env")):
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
        return


def _build_dsn() -> str:
    """CG_DSN이 있으면 그대로 쓰고, 없으면 DB_HOST·DB_PORT·DB_NAME·DB_USER·DB_PASSWORD로 만든다.
    비밀번호는 소스에 넣지 않고 .env 또는 환경변수로만 전달한다."""
    if os.environ.get("CG_DSN"):
        return os.environ["CG_DSN"]
    parts = {"host": "DB_HOST", "port": "DB_PORT", "dbname": "DB_NAME", "user": "DB_USER", "password": "DB_PASSWORD"}
    dsn = " ".join(f"{k}={os.environ[v]}" for k, v in parts.items() if os.environ.get(v))
    return dsn or "dbname=changegate"


_load_dotenv()
DSN = _build_dsn()


def connect() -> psycopg.Connection:
    """세션 시간대를 서울로 고정하고, 결과를 dict로 받는 연결을 만든다.
    격리 수준은 PostgreSQL 기본값인 READ COMMITTED를 쓴다."""
    return psycopg.connect(
        DSN,
        row_factory=dict_row,
        autocommit=True,  # 트랜잭션은 conn.transaction() 블록으로 명시적으로 묶는다
        options="-c timezone=Asia/Seoul -c lock_timeout=5s",
    )


class AppError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 업무 오류."""


class NotFound(AppError): ...
class PermissionDenied(AppError): ...
class InvalidInput(AppError): ...
class InvalidState(AppError): ...
class StaleVersion(AppError): ...
class ScheduleConflict(AppError): ...


def with_deadlock_retry(fn, *args, retries: int = 3, **kwargs):
    """교착 상태(40P01)·직렬화 실패(40001)로 트랜잭션이 취소되면 잠시 쉬었다가 다시 실행한다."""
    for attempt in range(1, retries + 1):
        try:
            return fn(*args, **kwargs)
        except (errors.DeadlockDetected, errors.SerializationFailure):
            if attempt == retries:
                raise
            time.sleep(0.05 * attempt)
