import random
from typing import ClassVar, List

try:
    from pydantic.v1 import BaseModel
except ImportError:
    from pydantic import BaseModel


class RequestBase(BaseModel):
    viewer_id: str = None
    tw_server_id: str = None  # 台湾需要

    #: 该请求可能用「会话失效」的响应表达业务错误（例如 clan_battle/top 在
    #: 行会币数过旧时会返回 status 3 /「回到标题界面」）。为 True 时，
    #: 客户端不把它当成顶号去让共享登录会话失效，交给调用方刷新数据后重试。
    session_error_may_be_business: ClassVar[bool] = False

    @property
    def header(self) -> bool:
        return False

    @property
    def crypted(self) -> bool:
        return True

    @property
    def url(self) -> str:
        raise NotImplementedError()


class ToolSdkLoginRequest(RequestBase):
    uid: str = None
    access_key: str = None
    platform: str = None
    channel_id: str = "1"

    @property
    def url(self) -> str:
        return "tool/sdk_login"

    @property
    def header(self) -> bool:
        return True


class CheckGameStartRequest(RequestBase):
    apptype: int = 0
    campaign_data: str = ""
    campaign_user: int = random.randint(0, 100000) & ~1

    @property
    def url(self) -> str:
        return "check/game_start"

    @property
    def header(self) -> bool:
        return True


class CheckAgreementRequest(RequestBase):
    @property
    def url(self) -> str:
        return "check/check_agreement"


class TWCheckGameStartRequest(RequestBase):
    """台服 11 步登录用的 ``/check/game_start``：只带 ``tw_server_id``。

    与 ``CheckGameStartRequest`` 区分开，避免把 ``apptype`` / ``campaign_*``
    这类国服字段带进台服引继流程（老的三要素直登仍沿用原请求类）。
    """

    @property
    def url(self) -> str:
        return "check/game_start"

    @property
    def header(self) -> bool:
        return True


class ToolCheckAgreementRequest(RequestBase):
    """台服游客注册前的匿名 ``/tool/check_agreement``。"""

    @property
    def url(self) -> str:
        return "tool/check_agreement"


class ToolSignupRequest(RequestBase):
    """台服游客注册的匿名 ``/tool/signup``。"""

    carrier: str = None
    agreement_ver: int = None
    policy_ver: int = None

    @property
    def url(self) -> str:
        return "tool/signup"


class AccountGetByTransitionCodeRequest(RequestBase):
    """按「玩家 ID + 引继密码 md5」查询可引继账号。"""

    input_viewer_id: int = None
    password: str = None

    @property
    def url(self) -> str:
        return "account/get_by_transition_code"


class AccountChainByTransitionCodeRequest(AccountGetByTransitionCodeRequest):
    """把目标账号引继到当前游客设备上。"""

    connect_type: int = None

    @property
    def url(self) -> str:
        return "account/chain_by_transition_code"


class SourceIniGetMaintenanceStatusRequest(RequestBase):
    @property
    def url(self) -> str:
        return "source_ini/get_maintenance_status?format=json"

    @property
    def crypted(self) -> bool:
        return False


class LoadIndexRequest(RequestBase):
    carrier: str = "OPPO"

    @property
    def url(self) -> str:
        return "load/index"


class HomeIndexRequest(RequestBase):
    message_id: int = 1
    tips_id_list: List[int] = []
    is_first: int = 1
    gold_history: int = 0

    @property
    def url(self) -> str:
        return "home/index"


class ClanBattleTopRequest(RequestBase):
    is_first: int = 0
    clan_id: int = None
    current_clan_battle_coin: int = None
    session_error_may_be_business: ClassVar[bool] = True

    @property
    def url(self) -> str:
        return "clan_battle/top"


class ClanBattleReloadDetailInfoRequest(RequestBase):
    clan_id: int = None
    clan_battle_id: int = None
    lap_num: int = None
    order_num: int = None

    @property
    def url(self) -> str:
        return "clan_battle/reload_detail_info"


class ClanBattleLogListRequest(RequestBase):
    clan_battle_id: int = None
    order_num: int = 0
    page: int = None
    phases: List[int] = [1, 2, 3, 4]
    report_types: List[int] = [1]
    hide_same_units: int = 0
    favorite_ids: list = []
    sort_type: int = 4

    @property
    def url(self) -> str:
        return "clan_battle/battle_log_list"


class ClanBattleTimeLineReportRequest(RequestBase):
    target_viewer_id: int = None
    clan_battle_id: int = None
    battle_log_id: int = None

    @property
    def url(self) -> str:
        return "clan_battle/timeline_report"


class ClanBattleSupportUnitList2Request(RequestBase):
    clan_id: int = None

    @property
    def url(self) -> str:
        return "clan_battle/support_unit_list_2"


class ClanInfoRequest(RequestBase):
    clan_id: int = None
    get_user_equip: int = 0

    @property
    def url(self) -> str:
        return "clan/info"


class ArenaInfoRequest(RequestBase):
    @property
    def url(self) -> str:
        return "arena/info"


class GrandArenaInfoRequest(RequestBase):
    @property
    def url(self) -> str:
        return "grand_arena/info"


class GrandArenaHistoryRequest(RequestBase):
    @property
    def url(self) -> str:
        return "grand_arena/history"


class GrandArenaHistoryDetailRequest(RequestBase):
    log_id: int = None

    @property
    def url(self) -> str:
        return "grand_arena/history_detail"


class ArenaRankingRequest(RequestBase):
    limit: int = 20
    page: int = None

    @property
    def url(self) -> str:
        return "arena/ranking"


class GrandArenaRankingRequest(RequestBase):
    limit: int = 20
    page: int = None

    @property
    def url(self) -> str:
        return "grand_arena/ranking"


class ProfileGetRequest(RequestBase):
    target_viewer_id: int = None

    @property
    def url(self) -> str:
        return "profile/get_profile"


class SupportUnitGetSettingRequest(RequestBase):
    @property
    def url(self) -> str:
        return "support_unit/get_setting"


class SupportUnitChangeSettingRequest(RequestBase):
    support_type: int = None
    position: int = None
    action: int = None
    unit_id: int = None

    @property
    def url(self) -> str:
        return "support_unit/change_setting"


class FriendFriendListRequest(RequestBase):
    @property
    def url(self) -> str:
        return "friend/friend_list"


class FriendPendingListRequest(RequestBase):
    @property
    def url(self) -> str:
        return "friend/pending_list"


class FriendRequestListRequest(RequestBase):
    @property
    def url(self) -> str:
        return "friend/request_list"


class FriendRequestRequest(RequestBase):
    target_viewer_id: int = None

    @property
    def url(self) -> str:
        return "friend/request"


class FriendAcceptRequest(RequestBase):
    target_viewer_id: int = None

    @property
    def url(self) -> str:
        return "friend/accept"


class FriendRejectRequest(RequestBase):
    target_viewer_id: int = None

    @property
    def url(self) -> str:
        return "friend/reject"


class FriendCancelRequest(RequestBase):
    target_viewer_id: int = None

    @property
    def url(self) -> str:
        return "friend/cancel"


class FriendRemoveRequest(RequestBase):
    target_viewer_id: int = None

    @property
    def url(self) -> str:
        return "friend/remove"
