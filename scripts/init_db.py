"""建库：按 Alembic 迁移建表（`alembic upgrade head`），可选灌演示数据。

用法：
    TRACK_DATABASE_URL=postgresql+psycopg://... python scripts/init_db.py
    python scripts/init_db.py --reset --with-demo      # 本地 sqlite，重建并灌 100 家 × 90 天
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

from app.db import build_session_factory  # noqa: E402
from scripts.demo_data import DEMO_AS_OF, reset_schema, seed_demo  # noqa: E402

DEFAULT_SQLITE = f"sqlite+pysqlite:///{ROOT / 'var' / 'track-metrics.db'}"


def database_url() -> str:
    return os.environ.get("TRACK_DATABASE_URL") or DEFAULT_SQLITE


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="先 drop_all 再迁移（仅本地/演示库）")
    parser.add_argument("--with-demo", action="store_true", help="灌 100 家 × 90 天虚构数据")
    parser.add_argument("--tables-only", action="store_true", help="跳过 alembic，直接 create_all")
    args = parser.parse_args()

    url = database_url()
    Path(ROOT / "var").mkdir(exist_ok=True)
    engine = create_engine(url, future=True)
    if args.reset:
        reset_schema(engine)
        print("reset: 已 drop/create 全部表（本次不走 alembic）")
    elif args.tables_only:
        from app.db import Base

        Base.metadata.create_all(engine)
        print("create_all: 已按 ORM 元数据建表")
    else:
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "head")
        print("alembic: upgrade head 完成")

    if args.with_demo:
        factory = build_session_factory(engine)
        with factory() as session:
            ids = seed_demo(session, companies=100, days=90, as_of=DEMO_AS_OF)
        print(f"demo: {len(ids)} 家企业 × 90 天，数据截至 {DEMO_AS_OF.isoformat()}")

    print(f"database: {url.split('@')[-1]}")
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
