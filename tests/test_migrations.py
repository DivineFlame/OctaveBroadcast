from __future__ import annotations


def test_migrations_match_models(app_env):
    """A fresh database built by migrations must equal the models (catches a forgotten migration)."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db import Base, get_engine, init_db

    init_db()
    with get_engine().connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == [], f"Models changed without a migration: {diff}"


def test_init_db_is_repeatable_and_adopts_old_databases(app_env):
    from alembic import command
    from sqlalchemy import inspect, text

    from app.db import alembic_config, get_engine, init_db

    # A database created by the first release (tables, but no alembic_version table)
    command.upgrade(alembic_config(), "0001")
    with get_engine().begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    init_db()
    init_db()
    tables = set(inspect(get_engine()).get_table_names())
    assert {"alembic_version", "users", "avatars", "plays", "runs", "webhook_events"} <= tables
    with get_engine().connect() as conn:
        assert conn.execute(text("select version_num from alembic_version")).scalar() == "0003"


def test_existing_data_moves_into_default_workspace(app_env):
    """Data from before workspaces existed ends up in a 'Default' workspace."""
    from alembic import command
    from sqlalchemy import text

    from app.db import alembic_config, get_engine

    cfg = alembic_config()
    command.upgrade(cfg, "0001")
    with get_engine().begin() as conn:
        conn.execute(text(
            "INSERT INTO avatars (id, name, status, progress, message, source_filename, source_path, consent_name, "
            "consent_text, patch_count, pack_bytes, created_at, updated_at) VALUES ('a1', 'Old', 'ready', 100, '', "
            "'', '', 'x', 'x', 0, 0, '2026-11-01', '2026-11-01')"))
        conn.execute(text(
            "INSERT INTO plays (id, slug, name, title, avatar_id, widget_src, widget_attrs, embed_origins, active, "
            "created_at, updated_at) VALUES ('p1', 'old', 'Old play', '', 'a1', '', '{}', '', 1, '2026-11-01', "
            "'2026-11-01')"))
        conn.execute(text(
            "INSERT INTO runs (id, token, play_id, viewer_id, viewer_name, source, status, user_agent, opened_at, "
            "disposition, transcript_url, recording_url, webhook_payload) VALUES ('r1', 't', 'p1', '', '', '', "
            "'ended', '', '2026-11-02', '', '', '', '')"))
    command.upgrade(cfg, "head")
    with get_engine().connect() as conn:
        ws = conn.execute(text("select id, name from workspaces")).all()
        assert [w[1] for w in ws] == ["Default"]
        for table in ("avatars", "plays", "runs"):
            assert conn.execute(text(f"select workspace_id from {table}")).scalar() == ws[0][0]
