from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "in",
    "into",
    "is",
    "it",
    "of",
    "on",
    "or",
    "psychology",
    "dark",
    "the",
    "to",
    "what",
    "why",
    "with",
    "you",
    "your",
}


def normalize_topic_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    filtered = {w for w in words if len(w) > 2 and w not in _STOPWORDS}
    return filtered if filtered else set(words)


def compute_topic_hash(title: str) -> str:
    tokens = sorted(normalize_topic_tokens(title))
    canonical = " ".join(tokens) if tokens else title.strip().lower()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    union = tokens_a | tokens_b
    if not union:
        return 0.0
    return len(tokens_a & tokens_b) / len(union)


class EpisodeLedger:
    """Manages data/episodes_index.json for topic deduplication and upload status tracking."""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = ledger_path

    def load(self) -> dict[str, Any]:
        if not self.ledger_path.is_file():
            return {
                "schemaVersion": 1,
                "episodes": [],
                "uploadedVideoIds": [],
                "usedTopicHashes": [],
            }
        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        data.setdefault("schemaVersion", 1)
        data.setdefault("episodes", [])
        data.setdefault("uploadedVideoIds", [])
        data.setdefault("usedTopicHashes", [])
        return data

    def save(self, data: dict[str, Any]) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.ledger_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp_path.replace(self.ledger_path)

    def list_previous_titles(self) -> list[str]:
        data = self.load()
        return [
            str(ep["title"])
            for ep in data.get("episodes", [])
            if isinstance(ep, dict) and ep.get("title")
        ]

    def is_duplicate_topic(self, candidate_title: str, similarity_threshold: float = 0.6) -> tuple[bool, str | None]:
        data = self.load()
        candidate_hash = compute_topic_hash(candidate_title)
        if candidate_hash in set(data.get("usedTopicHashes", [])):
            return True, f"Exact normalized topic hash match ({candidate_hash})"

        candidate_tokens = normalize_topic_tokens(candidate_title)
        for ep in data.get("episodes", []):
            if not isinstance(ep, dict):
                continue
            prev_title = str(ep.get("title", ""))
            if not prev_title:
                continue
            sim = jaccard_similarity(candidate_tokens, normalize_topic_tokens(prev_title))
            if sim >= similarity_threshold:
                return True, f"High keyword overlap ({sim:.0%}) with previous episode: {prev_title}"

        return False, None

    def upsert_episode(self, record: dict[str, Any]) -> None:
        data = self.load()
        episodes: list[dict[str, Any]] = data.setdefault("episodes", [])
        episode_id = record["episode_id"]
        topic_hash = record.get("topic_hash")

        now_iso = datetime.now(timezone.utc).isoformat()
        record["updated_at"] = now_iso

        updated = False
        for idx, existing in enumerate(episodes):
            if isinstance(existing, dict) and existing.get("episode_id") == episode_id:
                merged = {**existing, **record}
                episodes[idx] = merged
                updated = True
                break

        if not updated:
            record.setdefault("created_at", now_iso)
            episodes.append(record)

        used_hashes = set(data.get("usedTopicHashes", []))
        if topic_hash:
            used_hashes.add(str(topic_hash))
        data["usedTopicHashes"] = sorted(used_hashes)

        self.save(data)
