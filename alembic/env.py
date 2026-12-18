from alembic import context
from app import config
from app.db import Base, engine
import app.models  # noqa  (register tables)

target_metadata = Base.metadata


def run():
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=conn.dialect.name == "sqlite",
                          compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


run()
