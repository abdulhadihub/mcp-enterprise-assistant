"""In-memory stand-in for a SharePoint document library with item-level ACLs.

In the real system this would be Microsoft Graph (delegated or application
permissions). The reference keeps the ACL check here so the authorization
boundary is explicit and testable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .crm import NotFound
from .models import User


@dataclass(frozen=True)
class Document:
    id: str
    title: str
    content: str
    acl: frozenset[str]


class SharePointStore:
    def __init__(self, documents: list[Document]) -> None:
        self._documents = {doc.id: doc for doc in documents}

    @classmethod
    def from_file(cls, path: Path) -> "SharePointStore":
        raw: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            documents=[
                Document(
                    id=row["id"],
                    title=row["title"],
                    content=row["content"],
                    acl=frozenset(row.get("acl", [])),
                )
                for row in raw["documents"]
            ]
        )

    @staticmethod
    def _visible(user: User, document: Document) -> bool:
        if f"user:{user.id}" in document.acl:
            return True
        return any(f"group:{group}" in document.acl for group in user.groups)

    @staticmethod
    def _snippet(content: str, length: int = 180) -> str:
        return content if len(content) <= length else content[:length].rstrip() + "..."

    def search_documents(self, user: User, query: str, limit: int = 5) -> list[dict[str, Any]]:
        needle = query.strip().lower()
        if not needle:
            return []
        results: list[dict[str, Any]] = []
        for document in self._documents.values():
            if not self._visible(user, document):
                continue
            if needle in f"{document.title} {document.content}".lower():
                results.append(
                    {
                        "id": document.id,
                        "title": document.title,
                        "snippet": self._snippet(document.content),
                    }
                )
        results.sort(key=lambda item: item["title"])
        return results[: max(1, min(limit, 20))]

    def get_document(self, user: User, document_id: str) -> dict[str, Any]:
        document = self._documents.get(document_id)
        if document is None:
            raise NotFound("not_found")
        if not self._visible(user, document):
            raise NotFound("not_visible")
        return {
            "id": document.id,
            "title": document.title,
            "content": document.content,
        }
