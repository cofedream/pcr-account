"""pcr_client 好友协议模型与 BaseClient 便捷方法（离线，不联网）。"""

import unittest

from pcr_client.base import BaseClient
from pcr_client.errors import ApiException
from pcr_client.request import (
    FriendAcceptRequest,
    FriendCancelRequest,
    FriendFriendListRequest,
    FriendPendingListRequest,
    FriendRejectRequest,
    FriendRemoveRequest,
    FriendRequestListRequest,
    FriendRequestRequest,
)
from pcr_client.response import (
    FriendAcceptResponse,
    FriendCancelResponse,
    FriendRejectResponse,
    FriendRemoveResponse,
)


class RecordingClient(BaseClient):
    """只记录请求、返回预置响应的 BaseClient，用来验证便捷方法转发。"""

    def __init__(self, response=None, error=None):
        super().__init__()
        self.response = {} if response is None else response
        self.error = error
        self.requests = []

    async def callapi(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.response


class FriendListQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_friend_list_fetches_friends_and_parses_response(self):
        client = RecordingClient(
            response={
                "friend_list": [
                    {
                        "viewer_id": 1000000000001,
                        "name": "好友甲",
                        "level": 200,
                        "last_login_time": 1700000000,
                        "total_power": 1500000,
                        "friend_num": 12,
                    }
                ],
                "campaign_target_list": [
                    {"viewer_id": 1000000000001, "target_flag": True}
                ],
            }
        )

        result = await client.friend_list()

        self.assertEqual(len(client.requests), 1)
        request = client.requests[0]
        self.assertIsInstance(request, FriendFriendListRequest)
        self.assertEqual(request.url, "friend/friend_list")
        self.assertEqual(request.dict(exclude_none=True), {})
        self.assertEqual(result.friend_list[0].viewer_id, 1000000000001)
        self.assertEqual(result.friend_list[0].name, "好友甲")
        self.assertEqual(result.friend_list[0].level, 200)
        self.assertEqual(result.friend_list[0].last_login_time, 1700000000)
        self.assertEqual(result.friend_list[0].total_power, 1500000)
        self.assertEqual(result.friend_list[0].friend_num, 12)
        self.assertEqual(result.campaign_target_list[0].viewer_id, 1000000000001)
        self.assertTrue(result.campaign_target_list[0].target_flag)


    async def test_pending_list_fetches_incoming_requests_and_parses_response(self):
        client = RecordingClient(
            response={
                "pending_list": [
                    {
                        "viewer_id": 1000000000002,
                        "name": "申请人",
                        "level": 180,
                        "last_login_time": 1700000100,
                        "total_power": 900000,
                    }
                ],
                "friend_num": 8,
                "campaign_target_list": [],
            }
        )

        result = await client.friend_pending_list()

        self.assertEqual(len(client.requests), 1)
        request = client.requests[0]
        self.assertIsInstance(request, FriendPendingListRequest)
        self.assertEqual(request.url, "friend/pending_list")
        self.assertEqual(request.dict(exclude_none=True), {})
        self.assertEqual(result.pending_list[0].viewer_id, 1000000000002)
        self.assertEqual(result.pending_list[0].name, "申请人")
        self.assertEqual(result.pending_list[0].total_power, 900000)
        self.assertEqual(result.friend_num, 8)
        self.assertEqual(result.campaign_target_list, [])

    async def test_request_list_fetches_sent_requests_and_parses_response(self):
        client = RecordingClient(
            response={
                "request_list": [
                    {
                        "viewer_id": 1000000000003,
                        "name": "目标玩家",
                        "level": 150,
                        "total_power": 700000,
                    }
                ],
                "friend_num": 3,
                "campaign_target_list": [
                    {"viewer_id": 1000000000003, "target_flag": False}
                ],
            }
        )

        result = await client.friend_request_list()

        self.assertEqual(len(client.requests), 1)
        request = client.requests[0]
        self.assertIsInstance(request, FriendRequestListRequest)
        self.assertEqual(request.url, "friend/request_list")
        self.assertEqual(request.dict(exclude_none=True), {})
        self.assertEqual(result.request_list[0].viewer_id, 1000000000003)
        self.assertEqual(result.request_list[0].name, "目标玩家")
        self.assertEqual(result.friend_num, 3)
        self.assertEqual(result.campaign_target_list[0].viewer_id, 1000000000003)
        self.assertFalse(result.campaign_target_list[0].target_flag)


class FriendWriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_friend_request_sends_target_and_parses_favorite_unit(self):
        client = RecordingClient(
            response={
                "favorite_unit": {
                    "id": 1001,
                    "unit_level": 200,
                    "unit_rarity": 6,
                    "power": 12345,
                }
            }
        )

        result = await client.friend_request(1000000000005)

        self.assertEqual(len(client.requests), 1)
        request = client.requests[0]
        self.assertIsInstance(request, FriendRequestRequest)
        self.assertEqual(request.url, "friend/request")
        self.assertEqual(
            request.dict(exclude_none=True), {"target_viewer_id": 1000000000005}
        )
        self.assertEqual(result.favorite_unit.id, 1001)
        self.assertEqual(result.favorite_unit.unit_level, 200)
        self.assertEqual(result.favorite_unit.unit_rarity, 6)
        self.assertEqual(result.favorite_unit.power, 12345)

    async def test_write_operations_send_target_and_parse_empty_response(self):
        cases = [
            (
                "friend_accept",
                FriendAcceptRequest,
                "friend/accept",
                FriendAcceptResponse,
            ),
            (
                "friend_reject",
                FriendRejectRequest,
                "friend/reject",
                FriendRejectResponse,
            ),
            (
                "friend_cancel",
                FriendCancelRequest,
                "friend/cancel",
                FriendCancelResponse,
            ),
            (
                "friend_remove",
                FriendRemoveRequest,
                "friend/remove",
                FriendRemoveResponse,
            ),
        ]
        for method_name, request_class, url, response_class in cases:
            with self.subTest(endpoint=url):
                client = RecordingClient(response={})

                result = await getattr(client, method_name)(1000000000004)

                self.assertEqual(len(client.requests), 1)
                request = client.requests[0]
                self.assertIsInstance(request, request_class)
                self.assertEqual(request.url, url)
                self.assertEqual(
                    request.dict(exclude_none=True),
                    {"target_viewer_id": 1000000000004},
                )
                self.assertIsInstance(result, response_class)

    async def test_api_error_is_raised_unchanged(self):
        error = ApiException("好友接口错误", {"result_code": 999}, 999)
        client = RecordingClient(error=error)

        with self.assertRaises(ApiException) as ctx:
            await client.friend_remove(1000000000004)

        self.assertIs(ctx.exception, error)


if __name__ == "__main__":
    unittest.main()
