"""Source interface and the local-folder connector."""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class Item:
    path: str  # hierarchy path, '/'-separated, relative to the source root
    size: int
    modified: str


class Source(ABC):
    name = "source"

    @abstractmethod
    def list_items(self) -> list[Item]: ...

    @abstractmethod
    def fetch(self, item: Item) -> bytes: ...


IGNORED_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}


class LocalFolderSource(Source):
    name = "local"

    def __init__(self, root: Path):
        self.root = Path(root)

    def list_items(self) -> list[Item]:
        if not self.root.exists():
            return []
        out = []
        for p in sorted(self.root.rglob("*")):
            rel = p.relative_to(self.root)
            if not p.is_file() or any(part.startswith(".") for part in rel.parts):
                continue
            if p.name in IGNORED_NAMES or p.name.startswith("~$"):
                continue
            st = p.stat()
            out.append(Item(rel.as_posix(), st.st_size,
                            datetime.fromtimestamp(st.st_mtime, timezone.utc).replace(microsecond=0).isoformat()))
        return out

    def fetch(self, item: Item) -> bytes:
        return (self.root / item.path).read_bytes()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
