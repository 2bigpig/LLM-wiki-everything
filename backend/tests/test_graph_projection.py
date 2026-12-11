"""验证 Neo4j 回填使用的图谱投影数据。"""

from wiki_app import db
from wiki_app.models import Record
from wiki_app.modules.capture.service import ensure_inputs
from wiki_app.modules.graph.projection import build_projection


def test_link_resource_retains_kind_in_projection(environment):
    url = "https://example.com/article"
    with db.transaction() as session:
        record = Record(kind="link", title="测试文章", url=url)
        session.add(record)
        session.flush()
        (capture_input,) = ensure_inputs(session, record)

    with db.SessionLocal() as session:
        projection = build_projection(session)

    (resource,) = [node for node in projection.nodes if node.kind == "resource"]
    assert resource.identifier == capture_input.resource_id
    assert resource.properties == {"kind": "url", "label": url, "url": url}
