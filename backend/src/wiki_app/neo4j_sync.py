"""Explicit command for rebuilding the optional Neo4j graph projection."""

from wiki_app.modules.graph.projection import rebuild


def main():
    print(rebuild())


if __name__ == "__main__":
    main()
