"""已确认的主题别名；只按完整名称查找，领域限定词参与匹配。"""

from uuid import NAMESPACE_URL, uuid5

from wiki_app.modules.knowledge.service import title_key

# 每组的首项是图谱名称。模糊词和带其他领域限定的名称仍使用各自的键。
TOPIC_NAMES = {
    "检索增强生成": ("检索增强生成", "Retrieval-Augmented Generation", "Retrieval Augmented Generation", "RAG"),
}
TOPIC_KEYS = {key: tuple(title_key(name) for name in names) for key, names in TOPIC_NAMES.items()}
CANONICAL_KEYS = {alias: key for key, aliases in TOPIC_KEYS.items() for alias in aliases}


def topic_id(key: str) -> str:
    return str(uuid5(NAMESPACE_URL, "wiki-topic:" + key))
