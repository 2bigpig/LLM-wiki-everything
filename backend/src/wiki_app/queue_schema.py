"""为已有队列安装 Procrastinate 3.12 自带的数据库更新。"""

from importlib.resources import files

import psycopg

from wiki_app.config import get_settings

_PREFIX = "03.12.00_"


def upgrade_queue(dsn):
    migrations = files("procrastinate.sql").joinpath("migrations")
    if not migrations.joinpath(_PREFIX + "02_pre_retry_job_fail_on_queueing_lock_conflict.sql").is_file():
        raise RuntimeError("请先将 Procrastinate 安装到 3.12.0，再更新现有队列。")

    with psycopg.connect(dsn, autocommit=True) as connection:
        # 仅升级入口共用；CONCURRENTLY 必须独立执行，不能包进业务迁移事务。
        connection.execute("SELECT pg_advisory_lock(406024)")
        present = connection.execute("""
            SELECT EXISTS (SELECT 1 FROM pg_attribute
            WHERE attrelid = 'procrastinate_jobs'::regclass AND attname = 'lock_mode' AND NOT attisdropped)
        """).fetchone()[0]
        if not present:
            with connection.transaction():
                connection.execute(migrations.joinpath(_PREFIX + "01_pre_add_lock_mode.sql").read_text("utf-8"))
        fixed = connection.execute("""
            SELECT position('EXCEPTION WHEN unique_violation' IN
                pg_get_functiondef('procrastinate_retry_job_v2(bigint,timestamptz,integer,varchar,varchar)'::regprocedure)) > 0
        """).fetchone()[0]
        if not fixed:
            connection.execute(migrations.joinpath(_PREFIX + "02_pre_retry_job_fail_on_queueing_lock_conflict.sql").read_text("utf-8"))

        valid = connection.execute("""
            SELECT indisvalid FROM pg_index
            WHERE indexrelid = to_regclass('procrastinate_jobs_todo_doing_lock_idx_v1')
        """).fetchone()
        if valid is None or not valid[0]:
            if valid is not None:
                # CREATE INDEX CONCURRENTLY 中断后可能留下同名无效索引。
                connection.execute("DROP INDEX CONCURRENTLY procrastinate_jobs_todo_doing_lock_idx_v1")
            connection.execute(migrations.joinpath(_PREFIX + "03_pre_add_todo_doing_lock_index.sql").read_text("utf-8"))

        old_type, old_index = connection.execute("""
            SELECT to_regtype('procrastinate_job_to_defer_v1') IS NOT NULL,
                   to_regclass('procrastinate_jobs_id_lock_idx_v1') IS NOT NULL
        """).fetchone()
        if old_type:
            with connection.transaction():
                connection.execute(migrations.joinpath(_PREFIX + "50_post_add_lock_mode.sql").read_text("utf-8"))
        if old_index:
            connection.execute(migrations.joinpath(_PREFIX + "51_post_drop_id_lock_index.sql").read_text("utf-8"))


if __name__ == "__main__":
    upgrade_queue(get_settings().postgres_dsn)
    print("Procrastinate 队列结构已就绪")
