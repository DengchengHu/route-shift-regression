"""从本地规则和结案案例中检索事故处理参考资料。"""

import json
import re
import unicodedata
from math import sqrt
from pathlib import Path


DEFAULT_CORPUS = Path(__file__).with_name("knowledge_base.json")


def features(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    terms = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", normalized):
        if word[0].isascii():
            terms.add(word)
        else:
            terms.update(word[index:index + 2] for index in range(len(word) - 1))
    return terms


class KnowledgeBase:
    def __init__(self, path: Path = DEFAULT_CORPUS):
        documents = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(documents, list):
            raise ValueError("知识库文件应为文档数组。")
        self.documents = []
        seen = set()
        for document in documents:
            fields = ("id", "kind", "title", "text", "keywords")
            if not isinstance(document, dict) or any(not isinstance(document.get(key), str) or not document[key].strip() for key in fields):
                raise ValueError("知识文档需要提供 id、kind、title、text 和 keywords。")
            if document["kind"] not in {"rule", "case"} or document["id"] in seen:
                raise ValueError("知识文档类型无效或 ID 重复。")
            seen.add(document["id"])
            terms = features(f"{document['title']} {document['keywords']}")
            self.documents.append((document, terms))

    def search(self, query: str, limit: int = 3) -> list[dict]:
        query_terms = features(query)
        hits = []
        for document, terms in self.documents:
            common = query_terms & terms
            if not common:
                continue
            score = len(common) / sqrt(len(query_terms) * len(terms))
            hits.append({key: document[key] for key in ("id", "kind", "title", "text")} | {"score": round(score, 6)})
        return sorted(hits, key=lambda hit: (-hit["score"], hit["id"]))[:max(0, limit)]
