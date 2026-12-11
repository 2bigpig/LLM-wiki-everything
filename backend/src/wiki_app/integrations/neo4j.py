"""图谱投影使用的 Neo4j 连接。"""

from contextlib import contextmanager
from threading import Lock

from wiki_app.config import get_settings


class Neo4jUnavailable(RuntimeError):
    pass


_driver = None
_lock = Lock()


def get_driver():
    global _driver
    settings = get_settings()
    if not settings.neo4j.enabled:
        return None
    if not settings.neo4j_password.get_secret_value():
        raise Neo4jUnavailable("Neo4j 已启用，但未配置 NEO4J_PASSWORD。")
    with _lock:
        if _driver is None:
            try:
                from neo4j import GraphDatabase
            except ImportError as exc:
                raise Neo4jUnavailable("Neo4j 驱动未安装。") from exc
            _driver = GraphDatabase.driver(
                settings.neo4j_uri,
                auth=(settings.neo4j.user, settings.neo4j_password.get_secret_value()),
                connection_timeout=settings.neo4j.connect_timeout_seconds,
                connection_acquisition_timeout=settings.neo4j.connect_timeout_seconds,
                max_connection_pool_size=settings.neo4j.max_connection_pool_size,
            )
        return _driver


def verify_connectivity() -> bool:
    driver = get_driver()
    if driver is None:
        return False
    try:
        driver.verify_connectivity()
    except Exception as exc:
        raise Neo4jUnavailable("Neo4j 当前不可用。") from exc
    return True


@contextmanager
def read_transaction():
    driver = get_driver()
    if driver is None:
        raise Neo4jUnavailable("Neo4j 未启用。")
    from neo4j.exceptions import DriverError, Neo4jError

    config = get_settings().neo4j
    try:
        with driver.session(database=config.database) as session, session.begin_transaction(
            timeout=config.connect_timeout_seconds,
        ) as transaction:
            yield transaction
    except (Neo4jError, DriverError) as exc:
        raise Neo4jUnavailable(type(exc).__name__) from exc


def close_driver():
    global _driver
    with _lock:
        if _driver is not None:
            _driver.close()
            _driver = None
