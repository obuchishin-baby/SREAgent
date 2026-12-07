import hashlib
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import StringConstraints

from sre_agent.domain.models import Contract, KnowledgeRef, Text


Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")]
Applicability = Literal["generic", "matched", "unconfirmed"]
SECTION = re.compile(r"^## (.+?) \{#([a-z0-9][a-z0-9-]*)\}$", re.MULTILINE)


class ReleaseUnavailable(Exception):
    pass


class Document(Contract):
    document_id: Identifier
    version: Identifier
    source: Text
    path: Text
    review_status: Text
    reviewer: Text | None = None
    kind: Text
    services: tuple[Text, ...]
    software_versions: tuple[Text, ...] = ()
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

    def applicability(self, service: str, version: str | None) -> Applicability | None:
        if self.review_status != "reviewed" or not self.reviewer or self.kind != "generic_runbook":
            return None
        if service not in self.services and "*" not in self.services:
            return None
        if not self.software_versions:
            return "generic"
        if version is None:
            return "unconfirmed"
        return "matched" if version in self.software_versions else None


class Manifest(Contract):
    version: Identifier
    documents: tuple[Document, ...]


@dataclass(frozen=True)
class Chunk:
    ref: KnowledgeRef
    title: str
    text: str
    source: str
    path: str
    line: int
    applicability: Applicability


def contained_path(root: Path, path: str) -> Path:
    relative = Path(path)
    candidate = (root / relative).resolve()
    if relative.is_absolute() or ".." in relative.parts or not candidate.is_relative_to(root):
        raise ValueError("path outside knowledge root")
    return candidate


def load_manifest(root: Path, version: str) -> Manifest:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", version):
        raise ValueError("invalid knowledge version")
    try:
        data = contained_path(root, f"versions/{version}.json").read_bytes()
    except FileNotFoundError:
        try:
            data = contained_path(root, "manifest.json").read_bytes()
        except FileNotFoundError as exc:
            raise ReleaseUnavailable from exc
        manifest = Manifest.model_validate_json(data)
        if manifest.version != version:
            raise ReleaseUnavailable
    else:
        manifest = Manifest.model_validate_json(data)
        if manifest.version != version:
            raise ValueError("archive version does not match its manifest")
    if len({doc.document_id for doc in manifest.documents}) != len(manifest.documents):
        raise ValueError("duplicate document ID")
    return manifest


def document_chunks(root: Path, doc: Document, applicability: Applicability) -> Iterator[Chunk]:
    path = contained_path(root, doc.path)
    if path.suffix.lower() != ".md":
        raise ValueError("knowledge document must be Markdown")
    data = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != doc.sha256:
        raise ValueError("knowledge document digest mismatch")
    content = data.decode("utf-8")
    sections = list(SECTION.finditer(content))
    if not sections or len({section[2] for section in sections}) != len(sections):
        raise ValueError("missing or duplicate section ID")
    for index, section in enumerate(sections):
        end = sections[index + 1].start() if index + 1 < len(sections) else len(content)
        body = content[section.end():end].strip()
        if not body:
            raise ValueError("empty knowledge section")
        yield Chunk(
            ref=KnowledgeRef(
                knowledge_ref=f"{doc.document_id}@{doc.version}#{section[2]}",
                document_id=doc.document_id, version=doc.version, section=section[2],
            ),
            title=section[1], text=body, source=doc.source, path=doc.path,
            line=content.count("\n", 0, section.start()) + 1, applicability=applicability,
        )


def load_chunks(
    root: Path, release: str, service: str, version: str | None, check_deadline: Callable[[], None],
) -> Iterator[Chunk]:
    root = root.resolve()
    manifest = load_manifest(root, release)
    for doc in manifest.documents:
        check_deadline()
        applicability = doc.applicability(service, version)
        if applicability is not None:
            yield from document_chunks(root, doc, applicability)
