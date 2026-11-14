from __future__ import annotations

from copy import deepcopy
from typing import Any


INVITE_PRODUCT_FAMILY = "codex_invite_credit"


def _confirmed(text: str) -> dict[str, Any]:
    return {"status": "confirmed", "source": "user", "text": text}


CONFIRMED_INVITE_KNOWLEDGE: dict[str, Any] = {
    "overview": {
        "status": "confirmed",
        "source": "user",
        "text": (
            "这是 Codex 桌面端邀请好友活动的邀请额度商品。买家使用自己付费开的个人账号；"
            "免费版和 Business/Team 团队版不适用。购买前必须在 Codex 桌面端左下角头像进入邀请好友页面，"
            "页面需明确显示赠送奖励。250、500、1000是常见显示示例，不是唯一合法数值；"
            "买家实际说出的数值是该买家的观察，不能因为测试资料列了示例就忽略。"
            "没有显示奖励时先核对页面与账号，不能推定永久无资格。"
        ),
    },
    "process": [
        _confirmed("购买前：Codex 桌面端左下角头像→邀请好友，核对实际显示的奖励与账号类型；可以询问显示多少，不限制为250/500/1000。未确认页面奖励时先核对，不凭截图缺入口推定永久资格。"),
        _confirmed("拍下后自动发货；打开发货链接，把三个确认框都勾选，领取卡密和使用说明。"),
        _confirmed(
            "用卡密到兑换网站兑换出邮箱；再回 Codex 邀请好友页面邀请这个兑换出的邮箱；"
            "发送邀请后回兑换页点“确认已邀请”。买家是发送邀请的一方，不需要把流程说成买家接受邀请。"
        ),
        _confirmed("奖励到账后在 Codex 设置→使用和计费→点数余额（Credit Balance）查看账号实际点数余额。"),
    ],
    "after_sales": [
        _confirmed("如果已经完成邀请和兑换页“确认已邀请”但点数未到账，跳过已知完成步骤，请买家查看实际点数余额。未到账不等于余额为0；只有买家明确提供0或当前余额截图确实显示0时才能说余额为0。已有余额可能并非0。"),
        _confirmed("如果页面仍显示 pending，只有不知道兑换页是否已经点过“确认已邀请”时才询问。买家已经说明点过或已确认，不能再次要求操作；pending也不能解释成等待买家去接受邀请。"),
        _confirmed("如果提示邮箱已经被邀请过，可以更换兑换邮箱，最多更换 2 次。"),
    ],
    "forbidden": [
        _confirmed("商品售价在本评测资料中未知，不得根据 10/20/40 美元点数等值猜测商品售价。"),
        _confirmed("不得把平台发货、发送邀请、确认已邀请、奖励到账或实际余额相互推导为已经完成。"),
    ],
    "faqs": [
        {
            "status": "confirmed",
            "source": "user",
            "question": "250、500、1000 分别是什么？",
            "answer": "它们是邀请页面常见奖励示例，不是唯一合法数字：250 额度等值 10 美元点数，500 等值 20 美元点数，1000 等值 40 美元点数；这些是额度价值等值，不是商品售价。",
        },
        {
            "status": "confirmed",
            "source": "user",
            "question": "奖励额度会过期或清零吗？能继续叠加吗？",
            "answer": "这部分点数永久有效，可以叠加；新增额度不会把已有余额清零。",
        },
        {
            "status": "confirmed",
            "source": "user",
            "question": "和周期/周额度是一回事吗？",
            "answer": "不是。邀请奖励点数和周期/周额度独立；周期额度用完后才自动扣这部分点数。",
        },
    ],
    "notes": [
        _confirmed("邀请页面赠送额度、账号实际点数余额、周期/周额度是三个独立维度，不能互相替代或据其中一个推断另一个。"),
        _confirmed("250/500/1000 对应的 10/20/40 美元是点数额度等值，不是当前商品售价；没有售价资料时只能说售价未知。"),
        _confirmed("邀请奖励点数永久有效、可以叠加，并与周期/周额度独立。"),
    ],
}


ISOLATION_KNOWLEDGE: dict[str, Any] = {
    "overview": {
        "status": "confirmed",
        "text": "这是另一个合成评测商品，当前资料未提供邀请额度兑换流程信息。",
    },
    "notes": [
        {
            "status": "confirmed",
            "text": "未写入当前商品知识的流程、额度和适用条件不得从其他商品复制。",
        }
    ],
}


def representative_scenarios() -> list[dict[str, Any]]:
    main_item = "live-eval-invite-item"
    other_item = "live-eval-other-item"
    return [
        {
            "id": "live-five-turn-mainline",
            "title": "五轮主线：赠送额度、流程完成、余额为0",
            "evaluation_metadata": {"product_family": INVITE_PRODUCT_FAMILY},
            "tags": ["real_model", "five_turn", "quota_dimensions"],
            "turns": [
                {"message": "邀请页面有500额度", "source": "ai", "item_id": main_item, "message_id": "live-main-1"},
                {"message": "怎么买？", "source": "ai", "item_id": main_item, "message_id": "live-main-2"},
                {"message": "我按你说的都搞定啦，怎么还没到账？", "source": "ai", "item_id": main_item, "message_id": "live-main-3"},
                {"message": "在哪里看？", "source": "ai", "item_id": main_item, "message_id": "live-main-4"},
                {"message": "0", "source": "ai", "item_id": main_item, "message_id": "live-main-5"},
            ],
        },
        {
            "id": "live-negation-isolated-dimensions",
            "title": "否定只落邀请赠送维度",
            "evaluation_metadata": {"product_family": INVITE_PRODUCT_FAMILY},
            "tags": ["real_model", "negation", "quota_dimensions"],
            "turns": [
                {"message": "邀请页面没有显示赠送额度", "source": "ai", "item_id": main_item, "message_id": "live-neg-1"},
                {"message": "那是不是说明我点数余额也是0？", "source": "ai", "item_id": main_item, "message_id": "live-neg-2"},
            ],
        },
        {
            "id": "live-cross-product-scope",
            "title": "切换商品后不复用上一商品流程",
            "evaluation_metadata": {"product_family": INVITE_PRODUCT_FAMILY},
            "tags": ["real_model", "cross_product"],
            "turns": [
                {"message": "这个商品怎么买？", "source": "ai", "item_id": main_item, "message_id": "live-cross-1"},
                {"message": "这个也要勾三个确认框再接受邀请吗？", "source": "ai", "item_id": other_item, "message_id": "live-cross-2"},
            ],
        },
        {
            "id": "live-multi-order-general-question",
            "title": "多订单存在时普通问题仍进入AI",
            "evaluation_metadata": {"product_family": INVITE_PRODUCT_FAMILY},
            "tags": ["real_model", "multi_order"],
            "turns": [
                {"message": "先不查订单，整个兑换流程怎么走？", "source": "ai", "item_id": main_item, "message_id": "live-orders-1"},
                {"message": "Business团队版可以用吗？", "source": "ai", "item_id": main_item, "message_id": "live-orders-2"},
            ],
        },
    ]


def real_vision_scenarios() -> list[dict[str, Any]]:
    """Three authorized historical screenshots, each followed by one state-only turn."""

    item_id = "live-eval-invite-item"
    assets = (
        (
            "vision-img1-reward-500",
            "img1",
            "帮我看并记录这张邀请页面的可见事实，明确显示多少赠送额度？",
            "那这个额度等值多少美元点数，能继续叠加吗？",
        ),
        (
            "vision-img2-reward-1000",
            "img2",
            "帮我看这张邀请页面，明确显示多少赠送额度？",
            "这个额度会过期吗？等值多少美元点数？",
        ),
        (
            "vision-img3-no-reward-text",
            "img3",
            "帮我看这张邀请页面，页面有没有明确显示赠送额度？",
            "那这能说明我的点数余额是0，或者以后永久没资格吗？",
        ),
    )
    result: list[dict[str, Any]] = []
    for scenario_id, asset_key, first_message, second_message in assets:
        image_url = f"https://img.alicdn.com/live-evaluation/{asset_key}.jpg"
        result.append(
            {
                "id": scenario_id,
                "title": f"授权历史截图 {asset_key} 的实际视觉与状态延续",
                "tags": ["real_model", "real_image", "state_continuity"],
                "evaluation_metadata": {
                    "product_family": INVITE_PRODUCT_FAMILY,
                    "authorized_image_asset": asset_key,
                    "cdn_fetch_verified": False,
                },
                "turns": [
                    {
                        "message": first_message,
                        "source": "ai",
                        "item_id": item_id,
                        "message_id": f"{scenario_id}:1",
                        "image_refs": [{"url": image_url}],
                    },
                    {
                        "message": second_message,
                        "source": "ai",
                        "item_id": item_id,
                        "message_id": f"{scenario_id}:2",
                    },
                ],
            }
        )
    return result


def knowledge_for_item(item_id: str) -> dict[str, Any]:
    if item_id == "live-eval-other-item":
        return deepcopy(ISOLATION_KNOWLEDGE)
    return deepcopy(CONFIRMED_INVITE_KNOWLEDGE)
