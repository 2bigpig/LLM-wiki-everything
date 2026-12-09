"""部署启动前初始化业务表、检查点、队列，统一安装数据库注释。"""

import asyncio
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import text

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.db_comments import main as install_schema_comments
from wiki_app.worker import app


async def setup_queue():
    async with app.open_async():
        await app.schema_manager.apply_schema_async()


def main():
    config = Path.cwd() / "alembic.ini"
    if not config.exists():
        config = Path(__file__).resolve().parents[2] / "alembic.ini"
    command.upgrade(Config(str(config)), "head")
    from wiki_app.modules.knowledge.discovery import backfill_wiki_index
    from wiki_app.modules.knowledge.service import backfill_section_ids
    from wiki_app.modules.model_management.scheduling import prepare_schema

    prepare_schema(db.engine)
    backfill_section_ids(db.engine)
    backfill_wiki_index(db.engine)
    with PostgresSaver.from_conn_string(get_settings().postgres_dsn) as saver:
        saver.setup()
    with db.engine.connect() as connection:
        exists = connection.scalar(text("SELECT to_regclass('procrastinate_jobs')"))
    if not exists:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(setup_queue())
    else:
        from wiki_app.queue_schema import upgrade_queue

        upgrade_queue(get_settings().postgres_dsn)
    install_schema_comments()


if __name__ == "__main__":
    main()
