"""写路径资源锁，避免并发扣坨争用。"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Dict, Optional

from backend.bindings import StoreBindingMixin
from backend.store import SaltbrineStore

# 进程级命名锁注册表：SQLite 锁表在单进程多线程下受连接串行化影响，
# 需要一层线程互斥保证同进程并发请求对同一 resource_key 真正互斥；
# 数据库 sb_resource_lock 行仍承担跨进程/跨实例的锁语义与可观测状态。
_PROCESS_LOCKS: Dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _process_lock(resource_key: str) -> threading.Lock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(resource_key)
        if lock is None:
            lock = threading.Lock()
            _PROCESS_LOCKS[resource_key] = lock
        return lock


class ResourceMutex(StoreBindingMixin):
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def _parse_iso(self, value: str) -> datetime:
        if value.endswith("Z"):
            value = value[:-1]
        return datetime.fromisoformat(value)

    def acquire(self, resource_key: str, holder: str, ttl_seconds: int = 30) -> bool:
        # 先拿进程级互斥：同一资源键在本进程内同一时刻只放一个持有者进入
        proc_lock = _process_lock(resource_key)
        if not proc_lock.acquire(blocking=False):
            return False
        now = datetime.utcnow()
        expires = now + timedelta(seconds=ttl_seconds)
        now_s = now.replace(microsecond=0).isoformat() + "Z"
        exp_s = expires.replace(microsecond=0).isoformat() + "Z"
        try:
            with self.store.transaction() as conn:
                row = conn.execute(
                    "SELECT holder, expires_at FROM sb_resource_lock WHERE resource_key=?",
                    (resource_key,),
                ).fetchone()
                if row:
                    exp = self._parse_iso(row["expires_at"])
                    if exp > now and row["holder"] != holder:
                        return False
                conn.execute(
                    """
                    INSERT INTO sb_resource_lock(resource_key, holder, acquired_at, expires_at)
                    VALUES (?,?,?,?)
                    ON CONFLICT(resource_key) DO UPDATE SET
                        holder=excluded.holder,
                        acquired_at=excluded.acquired_at,
                        expires_at=excluded.expires_at
                    """,
                    (resource_key, holder, now_s, exp_s),
                )
        except Exception:
            proc_lock.release()
            raise
        return True

    def release(self, resource_key: str, holder: str) -> bool:
        row = self.store.fetch_one(
            "SELECT holder FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        )
        if not row or row["holder"] != holder:
            # 非持有者：不触碰进程锁
            return False
        self.store.execute("DELETE FROM sb_resource_lock WHERE resource_key=?", (resource_key,))
        proc_lock = _process_lock(resource_key)
        try:
            proc_lock.release()
        except RuntimeError:
            pass
        return True

    def sweep_expired(self) -> int:
        now_s = self.store.now_iso()
        with self.store.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM sb_resource_lock WHERE expires_at < ?",
                (now_s,),
            )
            return cur.rowcount

    def status(self, resource_key: str) -> Optional[dict]:
        row = self.store.fetch_one(
            "SELECT resource_key, holder, acquired_at, expires_at FROM sb_resource_lock WHERE resource_key=?",
            (resource_key,),
        )
        return row