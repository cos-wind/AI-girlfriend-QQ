"""彻底移除一个用户或群聊在本机留下的全部档案。

记忆 JSON 归 ``MemoryAdmin``；本模块只清理同一账号目录下的关系账本、语义记忆
与知识库。所有删除都按精确 scope 匹配（人物 ``private:<QQ>``、群聊
``group:<群号>``、群内成员 ``group:<群号>:user:<QQ>``），不做模糊推断。
删除前先用 sqlite 备份接口把三个库各复制一份，备份失败即中止，避免不可恢复。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

PERSON = re.compile(r"^person:(\d{1,20})$")
GROUP = re.compile(r"^group:(\d{1,20})$")
# 关系账本用 ["atri", person] 的紧凑 JSON 作主键。
RELATION_CHARACTER = "atri"


def target_scopes(conversation_id: str) -> tuple[str, str, list[str], list[str]]:
    """Return ``(kind, entity_id, exact_scopes, like_scopes)`` for a target id."""
    value = str(conversation_id or "").strip()
    person = PERSON.match(value)
    if person:
        user_id = person.group(1)
        return "person", user_id, [f"private:{user_id}"], [f"group:%:user:{user_id}"]
    group = GROUP.match(value)
    if group:
        group_id = group.group(1)
        return "group", group_id, [f"group:{group_id}"], [f"group:{group_id}:user:%"]
    raise ValueError("只能删除明确的人物或群聊")


def _scope_clause(exact: list[str], patterns: list[str]) -> tuple[str, list[str]]:
    parts = ["scope=?"] * len(exact) + ["scope LIKE ?"] * len(patterns)
    return "(" + " OR ".join(parts) + ")", [*exact, *patterns]


def _relation_keys(scopes: list[str]) -> list[str]:
    return [json.dumps([RELATION_CHARACTER, scope], ensure_ascii=False,
                       sort_keys=True, separators=(",", ":")) for scope in scopes]


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (name,)).fetchone() is not None


def _delete(db: sqlite3.Connection, sql: str, params: list[str]) -> int:
    try:
        return db.execute(sql, params).rowcount
    except sqlite3.OperationalError:
        # 旧版本库可能缺表；缺表等同于没有可删数据。
        return 0


def _purge_relationships(path: Path, scopes: list[str]) -> int:
    if not path.exists() or not scopes:
        return 0
    keys = _relation_keys(scopes)
    placeholders = ",".join("?" for _ in keys)
    removed = 0
    with sqlite3.connect(path, timeout=20) as db:
        for table, column in (("relationships", "id"), ("relationship_events", "relation"),
                              ("relationship_quotas", "relation"), ("relationship_concerns", "relation"),
                              ("relationship_novelty", "relation"), ("relationship_occurrences", "relation")):
            if not _table_exists(db, table):
                continue
            removed += _delete(db, f"DELETE FROM {table} WHERE {column} IN ({placeholders})", keys)
    return removed


def _purge_semantic(path: Path, exact: list[str], patterns: list[str]) -> int:
    if not path.exists():
        return 0
    clause, params = _scope_clause(exact, patterns)
    removed = 0
    with sqlite3.connect(path, timeout=20) as db:
        if not _table_exists(db, "semantic_entries"):
            return 0
        entries = f"(SELECT entry_id FROM semantic_entries WHERE {clause})"
        removed += _delete(db, f"DELETE FROM semantic_embeddings WHERE entry_id IN {entries}", params)
        removed += _delete(db, f"DELETE FROM semantic_entries_fts WHERE {clause}", params)
        removed += _delete(db, f"DELETE FROM semantic_entries WHERE {clause}", params)
    return removed


def _purge_knowledge(path: Path, exact: list[str], patterns: list[str]) -> int:
    if not path.exists():
        return 0
    clause, params = _scope_clause(exact, patterns)
    sources = f"(SELECT id FROM knowledge_sources WHERE {clause})"
    removed = 0
    with sqlite3.connect(path, timeout=20) as db:
        if not _table_exists(db, "knowledge_sources"):
            return 0
        for table in ("knowledge_card_contexts", "knowledge_cards", "knowledge_digest_jobs",
                      "knowledge_jobs", "knowledge_revisions", "knowledge_entity_members"):
            removed += _delete(db, f"DELETE FROM {table} WHERE source_id IN {sources}", params)
        # 成员行也可能只按 scope 归属，单独再清一遍本对象的 scope。
        removed += _delete(db, f"DELETE FROM knowledge_entity_members WHERE {clause}", params)
        for table in ("knowledge_card_preferences", "knowledge_separations", "knowledge_relations",
                      "knowledge_merge_history", "knowledge_catalog_state"):
            removed += _delete(db, f"DELETE FROM {table} WHERE {clause}", params)
        removed += _delete(db, f"DELETE FROM knowledge_sources WHERE {clause}", params)
    return removed


def backup_databases(memory_path: Path, backup_dir: Path, conversation_id: str) -> list[str]:
    """Copy the three scoped databases next to the JSON backups before deleting."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = str(conversation_id or "").replace(":", "-")
    made: list[str] = []
    for name in ("users.relationship.sqlite3", "semantic_memory.sqlite3", "knowledge.sqlite3"):
        source = Path(memory_path).with_name(name)
        if not source.exists():
            continue
        target = backup_dir / f"{name[:-len('.sqlite3')]}.purge-{suffix}-{stamp}.sqlite3"
        with sqlite3.connect(source, timeout=30) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
        made.append(str(target))
    return made


def _count_related(memory_path: Path, exact: list[str], patterns: list[str]) -> int:
    """数据行数之和；为零说明对象只剩 JSON 主记录（或根本不存在）。"""
    clause, params = _scope_clause(exact, patterns)
    keys = _relation_keys(exact)
    placeholders = ",".join("?" for _ in keys)
    queries = (
        ("users.relationship.sqlite3", "relationships",
         f"SELECT COUNT(*) FROM relationships WHERE id IN ({placeholders})", keys),
        ("semantic_memory.sqlite3", "semantic_entries",
         f"SELECT COUNT(*) FROM semantic_entries WHERE {clause}", params),
        ("knowledge.sqlite3", "knowledge_sources",
         f"SELECT COUNT(*) FROM knowledge_sources WHERE {clause}", params),
    )
    total = 0
    for name, table, sql, values in queries:
        path = Path(memory_path).with_name(name)
        if not path.exists():
            continue
        with sqlite3.connect(path, timeout=20) as db:
            if _table_exists(db, table):
                total += db.execute(sql, values).fetchone()[0]
    return total


def purge_target(memory_path: Path, backup_dir: Path, conversation_id: str, *, allow_empty: bool = False) -> dict:
    """Delete every non-JSON record belonging to one person or group."""
    kind, entity_id, exact, patterns = target_scopes(conversation_id)
    existing = _count_related(Path(memory_path), exact, patterns)
    if not existing:
        if not allow_empty:
            raise ValueError("对象不存在")
        # 只剩记忆主记录：没有任何库需要备份或清理。
        return {"kind": kind, "id": entity_id, "scopes": exact, "patterns": patterns,
                "counts": {"relationship": 0, "semantic": 0, "knowledge": 0}, "backups": []}
    backups = backup_databases(Path(memory_path), Path(backup_dir), f"{kind}:{entity_id}")
    memory_dir = Path(memory_path).parent
    counts = {
        "relationship": _purge_relationships(memory_dir / "users.relationship.sqlite3", exact),
        "semantic": _purge_semantic(memory_dir / "semantic_memory.sqlite3", exact, patterns),
        "knowledge": _purge_knowledge(memory_dir / "knowledge.sqlite3", exact, patterns),
    }
    return {"kind": kind, "id": entity_id, "scopes": exact, "patterns": patterns,
            "counts": counts, "backups": backups}
