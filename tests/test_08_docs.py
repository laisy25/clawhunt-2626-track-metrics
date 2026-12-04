"""文档与配置的「说得到 = 做得到」检查：README 必须把字段、口径、权限、环境变量写全。

防止后续改口径时文档漂移：字段改名或权限规则改动而 README 没跟上，这里会先红。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
ENV_EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")
REQUIREMENTS = (ROOT / "requirements.txt").read_text(encoding="utf-8")


def test_readme_documents_every_response_field():
    for field in (
        "active_days",
        "event_checkins",
        "resource_actions",
        "resource_breakdown",
        "faq_asks",
        "last_active_at",
        "site_percentiles",
        "sample_size",
        "p50",
        "p90",
        "health_score",
        "resource_hall_behavior",
        "weighted_points",
    ):
        assert field in README, f"README 缺字段说明：{field}"


def test_readme_documents_calibers_and_limits():
    assert "X-Data-As-Of" in README
    assert "30 / 90" in README or "30|90" in README
    assert "403" in README and "member" in README.lower()
    assert "200" in README
    assert "percentile_cont" in README
    assert "20%" in README or "0.2" in README
    assert "数据截至日期" in README
    # 明确写了「窗口锚在截至日」
    assert "data_as_of" in README


def test_readme_lists_evidence_and_commands():
    for name in ("evidence/tests.txt", "evidence/batch-bench.txt", "evidence/pg-live.txt"):
        assert name in README, f"README 未列证据：{name}"
    assert "python -m pytest" in README
    assert "scripts/init_db.py" in README
    assert "uvicorn" in README


def test_env_example_covers_every_setting():
    for key in (
        "TRACK_DATABASE_URL",
        "TRACK_SERVICE_TOKENS",
        "TRACK_EMPLOYEE_TOKENS",
        "TRACK_MEMBER_TOKENS",
        "TRACK_ALLOW_HEADER_PRINCIPAL",
        "TRACK_MAX_BATCH_SIZE",
    ):
        assert key in ENV_EXAMPLE, f".env.example 缺 {key}"


def test_requirements_pin_runtime_stack():
    for package in ("fastapi", "uvicorn", "SQLAlchemy", "alembic", "psycopg", "pytest"):
        assert package.lower() in REQUIREMENTS.lower(), package
    assert "==" in REQUIREMENTS  # 版本锁定，不做浮动依赖


def test_readme_has_no_placeholder_markers():
    for marker in ("TODO", "TBD", "待补充", "xxx", "XXXX"):
        assert marker not in README, f"README 残留占位符：{marker}"
