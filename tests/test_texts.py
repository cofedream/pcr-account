"""账号文本与选号逻辑：不需要 bot、数据库或游戏账号。"""

import unittest
from types import SimpleNamespace as NS

from pcr_account import texts
from pcr_client import Platform


def account(account_id, platform=0, name="栞栞", viewer_id=111, allow_others=0, default=0):
    return NS(
        id=account_id,
        user_id=100,
        platform=platform,
        name=name,
        viewer_id=viewer_id,
        allow_others=allow_others,
        is_default=default,
    )


class PlatformHelpersTests(unittest.TestCase):
    def test_platform_names_match_client_platform(self):
        self.assertEqual(
            texts.PLATFORM_NAMES,
            {
                Platform.b_id.value: "B服",
                Platform.qu_id.value: "渠道服",
                Platform.tw_id.value: "台服",
            },
        )

    def test_parse_platform_aliases(self):
        for text, expected in [
            ("B服", 0),
            ("b服", 0),
            ("B站", 0),
            ("官服", 0),
            ("b", 0),
            ("0", 0),
            ("渠道服", 1),
            ("渠道", 1),
            ("qu", 1),
            ("1", 1),
            ("台服", 2),
            ("tw", 2),
            ("2", 2),
            (" 台服 ", 2),
        ]:
            with self.subTest(text=text):
                self.assertEqual(texts.parse_platform(text), expected)
        for text in ("日服", "", None):
            with self.subTest(text=text):
                self.assertIsNone(texts.parse_platform(text))


class AccountOrderTests(unittest.TestCase):
    def test_default_account_marked_or_first(self):
        marked = account(3, platform=1, default=1)
        accounts = [account(1), account(2), marked]
        self.assertIs(texts.pick_default_account(accounts), marked)
        unmarked = [account(2), account(1)]
        self.assertIs(texts.pick_default_account(unmarked), unmarked[1])
        self.assertIsNone(texts.pick_default_account([]))

    def test_sort_accounts_by_platform_then_id(self):
        accounts = [account(5, platform=2), account(3, platform=0), account(1, platform=0)]
        sorted_accounts = texts.sort_accounts(accounts)
        self.assertEqual([item.id for item in sorted_accounts], [1, 3, 5])

    def test_group_default_accounts(self):
        first = account(1, platform=0, default=1)
        first.user_id = 1
        second = account(2, platform=0, default=0)
        second.user_id = 1
        other = account(3, platform=1, default=0)
        other.user_id = 2
        grouped = texts.group_default_accounts([first, second, other])
        self.assertIs(grouped[1], first)
        self.assertIs(grouped[2], other)


class DefaultFlagTests(unittest.TestCase):
    def test_split_default_flag(self):
        for token in ("默认", "[默认]", "设为默认", "作为默认"):
            with self.subTest(token=token):
                tokens, flag = texts.split_default_flag(
                    ["B绑定账号", "uid", "key", token]
                )
                self.assertTrue(flag)
                self.assertEqual(tokens, ["B绑定账号", "uid", "key"])
        tokens, flag = texts.split_default_flag(["绑定账号", "a", "b"])
        self.assertFalse(flag)
        self.assertEqual(tokens, ["绑定账号", "a", "b"])


class AccountTextTests(unittest.TestCase):
    def test_empty_list_points_to_help(self):
        text = texts.format_account_list([])
        self.assertIn("还没有绑定账号", text)
        self.assertIn("绑定账号帮助", text)

    def test_list_shows_default_marker_and_permission(self):
        accounts = [
            account(2, platform=2, name="台服号", viewer_id=222, allow_others=2),
            account(1, platform=0, name="栞栞", viewer_id=111, default=1),
        ]
        text = texts.format_account_list(accounts)
        self.assertIn("共 2 个", text)
        self.assertIn("1. B服：栞栞（游戏ID 111），触发权限：仅本人 [默认]", text)
        self.assertIn("2. 台服：台服号（游戏ID 222），触发权限：任何人", text)
        self.assertIn("切换默认账号", text)

    def test_list_falls_back_for_missing_fields(self):
        entry = NS(
            platform=1,
            name=None,
            viewer_id=None,
            allow_others=None,
            is_default=0,
        )
        text = texts.format_account_list([entry])
        self.assertIn("渠道服：未知昵称（游戏ID 未知ID）", text)
        self.assertIn("触发权限：仅本人", text)

    def test_bind_success_text(self):
        new_default = account(1, default=1)
        text = texts.format_bind_success(new_default, new_default)
        self.assertIn("绑定成功", text)
        self.assertIn("已设为默认账号", text)

        extra = account(2, default=0)
        text = texts.format_bind_success(extra, new_default)
        self.assertIn("绑定成功", text)
        self.assertIn("当前默认账号", text)
        self.assertIn("切换默认账号", text)

    def test_unbind_and_failure_texts(self):
        entry = account(1)
        done = texts.format_unbind_done(entry)
        self.assertIn("已解绑：B服：栞栞（游戏ID 111）", done)
        self.assertIn("监控", done)
        promoted = account(2, name="新默认", default=1)
        done = texts.format_unbind_done(entry, promoted)
        self.assertIn("已将 B服：新默认", done)

        self.assertIn("日服", texts.format_platform_unknown("日服"))
        self.assertIn("B服 / 渠道服 / 台服", texts.format_platform_unknown("日服"))
        self.assertIn("没有绑定 台服 账号", texts.format_not_bound(2))


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.b1 = account(1, platform=0, name="B1")
        self.b2 = account(2, platform=0, name="B2")
        self.qu = account(3, platform=1, name="QU")
        self.accounts = [self.b1, self.b2, self.qu]

    def test_selector_by_global_index(self):
        target, error = texts.resolve_account_selector("2", self.accounts)
        self.assertIsNone(error)
        self.assertIs(target, self.b2)

    def test_selector_by_platform_with_single_account(self):
        target, error = texts.resolve_account_selector("渠道服", self.accounts)
        self.assertIsNone(error)
        self.assertIs(target, self.qu)

    def test_selector_rejects_out_of_range_and_unknown(self):
        _, error = texts.resolve_account_selector("9", self.accounts)
        self.assertIn("超出范围", error)
        _, error = texts.resolve_account_selector("日服", self.accounts)
        self.assertIn("无法识别账号", error)
        _, error = texts.resolve_account_selector("", self.accounts)
        self.assertIn("请指定", error)

    def test_selector_ambiguous_platform_lists_options(self):
        _, error = texts.resolve_account_selector("B服", self.accounts)
        self.assertIn("B服绑定了 2 个账号", error)
        self.assertIn("1. B服：B1", error)
        self.assertIn("2. B服：B2", error)


class MonitorSelectorTests(unittest.TestCase):
    def setUp(self):
        self.b1 = account(1, platform=0, name="B1", default=1)
        self.b2 = account(2, platform=0, name="B2")
        self.qu = account(3, platform=1, name="QU")
        self.accounts = [self.b1, self.b2, self.qu]

    def test_empty_uses_default_account(self):
        target, error = texts.resolve_monitor_account("", self.accounts, self.b1)
        self.assertIsNone(error)
        self.assertIs(target, self.b1)

    def test_default_keywords_use_default_account(self):
        for token in ("默认", "[默认]", "当前"):
            with self.subTest(token=token):
                target, error = texts.resolve_monitor_account(
                    token, self.accounts, self.b2
                )
                self.assertIsNone(error)
                self.assertIs(target, self.b2)

    def test_index_selects_account(self):
        target, error = texts.resolve_monitor_account("2", self.accounts, self.b1)
        self.assertIsNone(error)
        self.assertIs(target, self.b2)

    def test_platform_name_selects_unique_account(self):
        target, error = texts.resolve_monitor_account("渠道服", self.accounts, self.b1)
        self.assertIsNone(error)
        self.assertIs(target, self.qu)

    def test_invalid_selector_returns_list(self):
        target, error = texts.resolve_monitor_account("9", self.accounts, self.b1)
        self.assertIsNone(target)
        self.assertIn("超出范围", error)
        target, error = texts.resolve_monitor_account("日服", self.accounts, self.b1)
        self.assertIsNone(target)
        self.assertIn("无法识别账号", error)

    def test_no_accounts_returns_hint(self):
        target, error = texts.resolve_monitor_account("", [])
        self.assertIsNone(target)
        self.assertIn("还没有绑定账号", error)


class UnbindTargetTests(unittest.TestCase):
    def setUp(self):
        self.b1 = account(1, platform=0, name="B1")
        self.b2 = account(2, platform=0, name="B2")
        self.qu = account(3, platform=1, name="QU")
        self.accounts = [self.b1, self.b2, self.qu]

    def test_empty_args_usage(self):
        target, error = texts.resolve_unbind_target([], self.accounts)
        self.assertIsNone(target)
        self.assertEqual(error, texts.UNBIND_USAGE)

    def test_unknown_platform(self):
        target, error = texts.resolve_unbind_target(["日服"], self.accounts)
        self.assertIsNone(target)
        self.assertIn("无法识别服务器", error)

    def test_not_bound_platform(self):
        target, error = texts.resolve_unbind_target(["台服"], self.accounts)
        self.assertIsNone(target)
        self.assertIn("没有绑定 台服 账号", error)

    def test_single_account_platform(self):
        target, error = texts.resolve_unbind_target(["渠道服"], self.accounts)
        self.assertIsNone(error)
        self.assertIs(target, self.qu)

    def test_global_index(self):
        target, error = texts.resolve_unbind_target(["2"], self.accounts)
        self.assertIsNone(error)
        self.assertIs(target, self.b2)

    def test_platform_with_index(self):
        target, error = texts.resolve_unbind_target(["B服", "2"], self.accounts)
        self.assertIsNone(error)
        self.assertIs(target, self.b2)

    def test_ambiguous_platform_requires_choice(self):
        target, error = texts.resolve_unbind_target(["B服"], self.accounts)
        self.assertIsNone(target)
        self.assertIn("绑定了 2 个账号", error)
        self.assertIn("解绑账号 1 或 解绑账号 B服 1", error)


if __name__ == "__main__":
    unittest.main()
