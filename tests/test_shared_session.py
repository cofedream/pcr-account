"""共享登录会话核心：状态、临时键合并、锁与登录权接口。"""

import asyncio
import time
import unittest

from pcr_account import (
    SharedSessionKey,
    SharedSessions,
    SharedSessionState,
)


def future() -> int:
    return int(time.time()) + 3600


def session_headers(sid: str, request_id: str = "req") -> dict:
    return {
        "SID": sid,
        "REQUEST-ID": request_id,
        "DEVICE-ID": "device",
        "APP-VER": "9.9.9",
        "MANIFEST-VER": "manifest",
        "RES-KEY": "res-key",
        "Not-A-Session-Header": "ignored",
    }


class SharedSessionStateTests(unittest.TestCase):
    def test_valid_session_needs_viewer_sid_and_freshness(self):
        state = SharedSessionState(
            viewer_id=111,
            platform=0,
            headers={"SID": "sid"},
            expires_at=future(),
        )
        self.assertTrue(state.is_valid())

        self.assertFalse(
            SharedSessionState(
                viewer_id=None, platform=0, headers={"SID": "sid"}
            ).is_valid()
        )
        self.assertFalse(
            SharedSessionState(viewer_id=111, platform=0, headers={}).is_valid()
        )
        self.assertFalse(
            SharedSessionState(
                viewer_id=111, platform=0, headers={"SID": "sid"}, invalidated=True
            ).is_valid()
        )
        self.assertFalse(
            SharedSessionState(
                viewer_id=111,
                platform=0,
                headers={"SID": "sid"},
                expires_at=int(time.time()) - 1,
            ).is_valid()
        )

    def test_expired_session_reports_expired_and_invalid(self):
        state = SharedSessionState(
            viewer_id=111,
            platform=0,
            headers={"SID": "sid"},
            expires_at=1000,
        )
        self.assertTrue(state.is_expired(now=1001))
        self.assertFalse(state.is_expired(now=999))
        self.assertFalse(state.is_valid(now=1001))


class SharedSessionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.shared = SharedSessions()
        self.key = self.shared.key(111, 0)

    async def test_login_publishes_session_headers_and_metadata(self):
        reset_at = future()
        async with self.shared.login(self.key) as lease:
            self.assertIsNone(lease.session)
            result = lease.publish(
                session_headers("sid-1"),
                viewer_id=111,
                expires_at=reset_at,
            )

        snapshot = self.shared.snapshot(111, 0)
        self.assertIsNotNone(snapshot)
        self.assertEqual(
            snapshot.headers,
            {
                "SID": "sid-1",
                "REQUEST-ID": "req",
                "DEVICE-ID": "device",
                "APP-VER": "9.9.9",
                "MANIFEST-VER": "manifest",
                "RES-KEY": "res-key",
            },
        )
        self.assertEqual(snapshot.viewer_id, 111)
        self.assertEqual(snapshot.expires_at, reset_at)
        self.assertFalse(snapshot.invalidated)
        self.assertTrue(snapshot.is_valid())
        self.assertIsNotNone(result)

    async def test_snapshot_is_a_copy(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("sid-1"), viewer_id=111)
        snapshot = self.shared.snapshot(111, 0)
        snapshot.headers["SID"] = "tampered"
        snapshot.invalidated = True
        fresh = self.shared.snapshot(111, 0)
        self.assertEqual(fresh.headers["SID"], "sid-1")
        self.assertFalse(fresh.invalidated)

    async def test_request_adopts_current_headers_and_publishes_updates(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("sid-1"), viewer_id=111, expires_at=future())

        async with self.shared.request(self.key) as lease:
            target = {"OTHER": "keep"}
            lease.adopt(target)
            self.assertEqual(target["SID"], "sid-1")
            self.assertEqual(target["REQUEST-ID"], "req")
            self.assertEqual(target["OTHER"], "keep")
            self.assertEqual(lease.viewer_id, 111)
            self.assertFalse(lease.invalidated)
            lease.publish(
                {"SID": "sid-2", "REQUEST-ID": "req-2"}, replace=False
            )

        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "sid-2")
        self.assertEqual(snapshot.headers["REQUEST-ID"], "req-2")
        # 未指定的会话头保留
        self.assertEqual(snapshot.headers["DEVICE-ID"], "device")

    async def test_request_publish_does_not_clear_invalidated(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("sid-1"), viewer_id=111, expires_at=future())
        async with self.shared.request(self.key) as lease:
            lease.invalidate()

        async with self.shared.request(self.key) as lease:
            lease.publish({"SID": "sid-2"}, replace=True)

        snapshot = self.shared.snapshot(111, 0)
        self.assertTrue(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "sid-2")

    async def test_login_publish_clears_invalidated(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("sid-1"), viewer_id=111, expires_at=future())
        async with self.shared.login(self.key) as lease:
            lease.invalidate()

        async with self.shared.login(self.key) as lease:
            lease.publish({"SID": "sid-2"}, viewer_id=111, expires_at=future())

        snapshot = self.shared.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "sid-2")

    async def test_failed_login_does_not_publish_or_change_state(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("old"), viewer_id=111, expires_at=future())
        async with self.shared.login(self.key) as lease:
            lease.invalidate()

        # 模拟登录失败：取得登录权后什么都没发布
        async with self.shared.login(self.key) as lease:
            self.assertTrue(lease.invalidated)

        snapshot = self.shared.snapshot(111, 0)
        self.assertTrue(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "old")

    async def test_pending_key_merges_into_formal_key(self):
        pending = self.shared.pending_key(0, "uid")
        self.assertTrue(pending.is_pending)
        self.assertIsNone(self.shared.snapshot_key(pending))

        async with self.shared.login(pending) as lease:
            lease.publish(session_headers("sid-1"), viewer_id=111, expires_at=future())

        self.assertIsNone(self.shared.snapshot_key(pending))
        snapshot = self.shared.snapshot(111, 0)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.headers["SID"], "sid-1")
        self.assertEqual(snapshot.viewer_id, 111)

    async def test_pending_request_publishes_viewer_id_and_merges(self):
        pending = self.shared.pending_key(0, "uid")
        async with self.shared.request(pending) as lease:
            lease.publish({"SID": "sid-1"}, viewer_id=111, expires_at=future())
        self.assertIsNotNone(self.shared.snapshot(111, 0))
        self.assertIsNone(self.shared.snapshot_key(pending))

    async def test_key_equality_and_formal_key(self):
        self.assertEqual(SharedSessionKey.for_viewer(111, 0), self.key)
        self.assertFalse(self.key.is_pending)
        self.assertNotEqual(self.shared.pending_key(0, "a"), self.shared.pending_key(0, "b"))

    async def test_requests_are_serialized_adopt_send_publish(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("sid-0"), viewer_id=111, expires_at=future())

        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        order = []
        second_saw = {}

        async def first():
            async with self.shared.request(self.key) as lease:
                order.append("first-enter")
                first_entered.set()
                await release_first.wait()
                lease.publish({"SID": "sid-1", "REQUEST-ID": "req-1"}, replace=False)
                order.append("first-publish")

        async def second():
            await first_entered.wait()
            async with self.shared.request(self.key) as lease:
                order.append("second-enter")
                lease.adopt(second_saw)
                lease.publish({"SID": "sid-2"}, replace=False)

        first_task = asyncio.create_task(first())
        await first_entered.wait()
        second_task = asyncio.create_task(second())
        await asyncio.sleep(0.02)
        self.assertEqual(order, ["first-enter"])
        release_first.set()
        await asyncio.wait_for(
            asyncio.gather(first_task, second_task), timeout=1
        )

        self.assertEqual(order, ["first-enter", "first-publish", "second-enter"])
        self.assertEqual(second_saw["SID"], "sid-1")
        self.assertEqual(second_saw["REQUEST-ID"], "req-1")

    async def test_nested_request_inside_login_does_not_deadlock(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("sid-1"), viewer_id=111, expires_at=future())

            async with self.shared.request(self.key) as nested:
                self.assertIsNone(nested.session)
                self.assertEqual(nested.headers, {})
                # 登录过程中的嵌套请求不发布中间状态，避免登录失败把会话标成有效
                nested.publish({"SID": "partial"}, replace=True)

        # 登录成功前发布的旧状态保持不变
        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "sid-1")

    async def test_second_login_waits_for_first_and_sees_published_session(self):
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        logins = []

        async def login_once():
            async with self.shared.login(self.key) as lease:
                if lease.session is not None and lease.session.is_valid():
                    return "skipped"
                logins.append(1)
                if len(logins) == 1:
                    first_entered.set()
                    await release_first.wait()
                lease.publish(
                    session_headers("sid-login"),
                    viewer_id=111,
                    expires_at=future(),
                )
                return "logged-in"

        first_task = asyncio.create_task(login_once())
        await first_entered.wait()
        second_task = asyncio.create_task(login_once())
        await asyncio.sleep(0.02)
        self.assertEqual(len(logins), 1)
        release_first.set()
        first_result, second_result = await asyncio.wait_for(
            asyncio.gather(first_task, second_task), timeout=1
        )
        self.assertEqual(first_result, "logged-in")
        self.assertEqual(second_result, "skipped")
        self.assertEqual(len(logins), 1)

    async def test_waiting_pending_login_resolves_merged_formal_session(self):
        pending = self.shared.pending_key(0, "uid")
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        logins = []

        async def login_once():
            async with self.shared.login(pending) as lease:
                if lease.session is not None and lease.session.is_valid():
                    return "skipped", lease.key
                logins.append(1)
                if len(logins) == 1:
                    first_entered.set()
                    await release_first.wait()
                lease.publish(
                    session_headers("sid"),
                    viewer_id=111,
                    expires_at=future(),
                )
                return "logged-in", lease.key

        first_task = asyncio.create_task(login_once())
        await first_entered.wait()
        second_task = asyncio.create_task(login_once())
        await asyncio.sleep(0.02)
        self.assertEqual(len(logins), 1)
        release_first.set()
        first_result, second_result = await asyncio.wait_for(
            asyncio.gather(first_task, second_task), timeout=1
        )

        formal = SharedSessionKey.for_viewer(111, 0)
        self.assertEqual(first_result, ("logged-in", formal))
        self.assertEqual(second_result, ("skipped", formal))
        self.assertEqual(len(logins), 1)
        self.assertIsNone(self.shared.snapshot_key(pending))

    async def test_stale_request_publish_does_not_overwrite_new_login(self):
        pending = self.shared.pending_key(0, "uid")
        async with self.shared.login(self.key) as lease:
            lease.publish(session_headers("old"), viewer_id=111, expires_at=future())

        async def login_from_pending():
            async with self.shared.login(pending) as lease:
                lease.publish(
                    session_headers("new"),
                    viewer_id=111,
                    expires_at=future(),
                )

        async with self.shared.request(self.key) as lease:
            await login_from_pending()
            lease.publish({"SID": "stale"}, replace=True)

        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "new")

    async def test_pending_and_formal_logins_are_serialized(self):
        """临时键登录期间，正式键登录必须等它发布完再检查，不能并发登录。"""
        pending = self.shared.pending_key(0, "uid")
        order = []
        pending_entered = asyncio.Event()
        release_pending = asyncio.Event()

        async def pending_login():
            async with self.shared.login(pending) as lease:
                pending_entered.set()
                await release_pending.wait()
                lease.publish(
                    session_headers("sid-pending"),
                    viewer_id=111,
                    expires_at=future(),
                )
                order.append("pending-publish")

        async def formal_login():
            async with self.shared.login(self.key) as lease:
                order.append("formal-enter")
                if lease.session is not None and lease.session.is_valid():
                    return
                order.append("formal-login")
                lease.publish(
                    session_headers("sid-formal"),
                    viewer_id=111,
                    expires_at=future(),
                )

        first = asyncio.create_task(pending_login())
        await pending_entered.wait()
        second = asyncio.create_task(formal_login())
        await asyncio.sleep(0.02)
        # 临时键登录持有登录权时，正式键登录不得并发进入或发布。
        self.assertEqual(order, [])
        self.assertFalse(second.done())

        release_pending.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=1)

        # 正式键登录等到临时键发布会话后直接复用，不发生第二次登录。
        self.assertEqual(order, ["pending-publish", "formal-enter"])
        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "sid-pending")

    async def test_record_does_not_overwrite_newer_session_headers(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(
                session_headers("sid-new"), viewer_id=111, expires_at=future()
            )

        result = self.shared.record(
            self.key,
            session_headers("sid-old"),
            viewer_id=111,
            expires_at=future(),
        )

        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "sid-new")
        self.assertIsNotNone(result)

    async def test_record_preserves_invalidated_by_default(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(
                session_headers("sid-1"), viewer_id=111, expires_at=future()
            )
        async with self.shared.login(self.key) as lease:
            lease.invalidate()

        self.shared.record(
            self.key,
            session_headers("sid-1"),
            viewer_id=111,
            expires_at=future(),
        )

        self.assertTrue(self.shared.snapshot(111, 0).invalidated)

    async def test_forget_pending_only_clears_the_pending_key(self):
        pending = self.shared.pending_key(0, "uid")
        async with self.shared.login(pending) as lease:
            lease.publish(
                session_headers("sid-1"), viewer_id=111, expires_at=future()
            )

        self.shared.forget(pending)

        snapshot = self.shared.snapshot(111, 0)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.headers["SID"], "sid-1")
        self.assertIsNone(self.shared.snapshot_key(pending))

    async def test_clear_releases_idle_locks_and_login_depth(self):
        async with self.shared.login(self.key) as lease:
            lease.publish(
                session_headers("sid-1"), viewer_id=111, expires_at=future()
            )

        self.shared.clear()

        self.assertEqual(self.shared._locks, {})
        self.assertEqual(self.shared._login_depth, {})

    async def test_forget_drops_idle_lock_for_key(self):
        pending = self.shared.pending_key(0, "uid")
        async with self.shared.request(pending) as lease:
            lease.publish(
                {"SID": "sid-1"}, viewer_id=111, expires_at=future()
            )

        self.shared.forget(pending)

        self.assertNotIn(pending, self.shared._locks)
        self.assertNotIn(pending, self.shared._redirects)


if __name__ == "__main__":
    unittest.main()
