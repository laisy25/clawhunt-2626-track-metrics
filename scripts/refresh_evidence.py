"""一键刷新证据文件（全部 UTF-8、LF）。

    TRACK_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5437/track2626 \
        python scripts/refresh_evidence.py

产物：
    evidence/tests.txt        pytest 全量输出（汇总行只有一处 passed）
    evidence/pg-migrate.txt   真 PostgreSQL 上 `alembic upgrade head` 建表
    evidence/batch-bench.txt  PostgreSQL + uvicorn 的 200 家批量基准
    evidence/pg-live.txt      PostgreSQL 实跑：percentile_cont 对照、部分唯一索引、接口口径
    evidence/http-demo.txt    真 HTTP 冒烟记录

四个 PG 环节各用一个独立库（`<库名>_mig/_bench/_live/_http`），互不污染；
不设 TRACK_DATABASE_URL 时只刷新 tests.txt 并给出提示。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"


def run(cmd: list[str], *, env_extra: dict[str, str] | None = None) -> tuple[int, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def write(name: str, content: str) -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / name).write_text(content, encoding="utf-8", newline="\n")
    print(f"  -> evidence/{name}  ({len(content.splitlines())} 行)")


def with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/" + name, parts.query, parts.fragment))


def ensure_database(url: str, name: str) -> str:
    """在同一个 PG 实例上确保独立库存在（不存在则建），返回该库的 URL。"""
    parts = urlsplit(url)
    admin_url = urlunsplit((parts.scheme, parts.netloc, "/postgres", parts.query, parts.fragment))
    engine = create_engine(admin_url, future=True, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine.dispose()
    return with_database(url, name)


def main() -> int:
    pg_url = os.environ.get("TRACK_DATABASE_URL") or ""
    is_pg = pg_url.startswith("postgresql")

    print("[1/6] pytest 全量")
    code, out = run([sys.executable, "-m", "pytest"])
    write("tests.txt", out)
    if code != 0:
        print(out[-3000:])
        return code

    # 进程内（SQLite）基准的采样明细单独留一份，便于与 PG 数字对照
    code, out = run(
        [sys.executable, "-m", "pytest", "tests/test_02_batch_benchmark.py", "-s", "-p", "no:randomly"]
    )
    write("batch-bench-sqlite.txt", out)
    if code != 0:
        print(out[-3000:])
        return code

    if not is_pg:
        print("未设置 TRACK_DATABASE_URL(postgresql+psycopg://...)：跳过 PG 迁移、基准、实跑与 HTTP 冒烟")
        return 0

    base_db = (urlsplit(pg_url).path or "/track2626").lstrip("/") or "track2626"

    print("[2/6] PostgreSQL 迁移（alembic upgrade head）")
    mig_url = ensure_database(pg_url, f"{base_db}_mig")
    code, out = run([sys.executable, "scripts/init_db.py"], env_extra={"TRACK_DATABASE_URL": mig_url})
    write("pg-migrate.txt", out)
    if code != 0:
        print(out[-3000:])
        return code

    print("[3/6] PostgreSQL 批量基准（200 家 / 90 天）")
    bench_url = ensure_database(pg_url, f"{base_db}_bench")
    code, out = run([sys.executable, "scripts/bench_batch.py"], env_extra={"TRACK_DATABASE_URL": bench_url})
    if not (EVIDENCE / "batch-bench.txt").exists():
        write("batch-bench.txt", out)
    print(out)
    if code != 0:
        return code

    print("[4/6] PostgreSQL 实跑（percentile_cont 对照 + 部分唯一索引）")
    live_url = ensure_database(pg_url, f"{base_db}_live")
    code, out = run(
        [sys.executable, "-m", "pytest", "tests/test_07_pg_dialect.py", "-v"],
        env_extra={"TRACK_PG_URL": live_url},
    )
    write("pg-live.txt", out)
    if code != 0:
        print(out[-3000:])
        return code

    print("[5/6] 真 HTTP 冒烟")
    http_url = ensure_database(pg_url, f"{base_db}_http")
    code, out = run([sys.executable, "scripts/http_demo.py"], env_extra={"TRACK_DATABASE_URL": http_url})
    write("http-demo.txt", out)
    if code != 0:
        print(out[-3000:])
        return code

    capacity_url = os.environ.get("TRACK_CAPACITY_URL")
    if capacity_url:
        print("[6/6] 容量视角（1 万家企业 / 90 万行）")
        code, out = run(
            [sys.executable, "scripts/bench_capacity.py"],
            env_extra={"TRACK_CAPACITY_URL": capacity_url},
        )
        print(out)
        if code != 0:
            return code
    else:
        print("[6/6] 未设置 TRACK_CAPACITY_URL：跳过容量视角（不影响四条验收的证据）")

    print("证据已刷新")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
