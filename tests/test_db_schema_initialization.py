from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import inspect

from mvp import db
from mvp.pipeline import store


def test_concurrent_schema_initialization_is_serialized(tmp_path, monkeypatch):
    database_path = tmp_path / "concurrent-init.db"
    monkeypatch.setenv("MVP_DB_URL", f"sqlite:///{database_path}")
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db._engine = None
    db._SessionLocal = None

    try:
        initializers = [db.init_db, store.initialize] * 6
        with ThreadPoolExecutor(max_workers=len(initializers)) as executor:
            list(executor.map(lambda initialize: initialize(), initializers))

        inspector = inspect(db.get_engine())
        assert inspector.has_table("research_run")
        assert inspector.has_index("research_run", "ix_research_run_project_id")
    finally:
        db.get_engine().dispose()
        db._engine = None
        db._SessionLocal = None
