"""Explicit command for rebuilding the optional Neo4j graph projection."""

from wiki_app import db
from wiki_app.modules.graph.projection import rebuild


def main():
    with db.read_snapshot() as session:
        result = rebuild(session)
    print(result)


if __name__ == "__main__":
    main()
