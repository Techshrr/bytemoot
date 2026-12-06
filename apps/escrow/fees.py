"""Deterministic 4-tier escrow fee schedule with level discounts and drumstick offset."""

from __future__ import annotations

from dataclasses import dataclass

from apps.economy.services import (
    ESCROW_DRUMSTICK_DISCOUNT_CENTS,
    ESCROW_DRUMSTICK_DISCOUNT_COST,
)

FEE_TIERS = (
    {
        "key": "micro",
        "label": "小额普惠档",
        "range": "¥1 – ¥199.99",
        "rate_label": "固定 ¥5",
        "min_label": "¥5",
        "max_label": "¥5",
        "note": "覆盖闲置小鸡与剩余价值转账，降低小额担保门槛",
    },
    {
        "key": "standard",
        "label": "常规标准档",
        "range": "¥200 – ¥1,999.99",
        "rate_label": "2.5%",
        "min_label": "¥6",
        "max_label": "¥50",
        "note": "主力年付 VPS、域名或常规拼车整单区间",
    },
    {
        "key": "large",
        "label": "大额优享档",
        "range": "¥2,000 – ¥9,999.99",
        "rate_label": "2.0%",
        "min_label": "¥50",
        "max_label": "¥180",
        "note": "独服托管、稀缺老套餐与高价值资产转让",
    },
    {
        "key": "enterprise",
        "label": "超大额封顶档",
        "range": "¥10,000 及以上",
        "rate_label": "1.5%",
        "min_label": "¥180",
        "max_label": "¥300 封顶",
        "note": "单笔手续费上限 ¥300，保障大额交易安全不溢价",
    },
)


@dataclass(frozen=True)
class FeeBreakdown:
    amount_cents: int
    tier_key: str
    tier_label: str
    base_fee_cents: int
    level_discount_rate_pct: int
    level_discount_cents: int
    drumsticks_spent: int
    drumstick_discount_cents: int
    final_fee_cents: int


def _level_multiplier_pct(level: int) -> int:
    lvl = max(0, int(level or 0))
    if lvl >= 5:
        return 80
    if lvl >= 3:
        return 90
    return 100


def calculate_escrow_fee(
    *, amount_cents: int, payer_level: int = 0, use_drumsticks: bool = False
) -> FeeBreakdown:
    cents = int(amount_cents)
    if cents < 100:
        raise ValueError("Escrow amount must be at least 100 cents (¥1.00).")

    if cents < 20_000:
        tier_key, tier_label = "micro", "小额普惠档"
        base_fee = 500
    elif cents < 200_000:
        tier_key, tier_label = "standard", "常规标准档"
        raw = (cents * 25 + 500) // 1000
        base_fee = max(600, min(5_000, raw))
    elif cents < 1_000_000:
        tier_key, tier_label = "large", "大额优享档"
        raw = (cents * 20 + 500) // 1000
        base_fee = max(5_000, min(18_000, raw))
    else:
        tier_key, tier_label = "enterprise", "超大额封顶档"
        raw = (cents * 15 + 500) // 1000
        base_fee = max(18_000, min(30_000, raw))

    multiplier = _level_multiplier_pct(payer_level)
    after_level = (base_fee * multiplier + 50) // 100
    level_discount = base_fee - after_level

    drumsticks_spent = 0
    drumstick_discount = 0
    if use_drumsticks and after_level > 0:
        drumsticks_spent = ESCROW_DRUMSTICK_DISCOUNT_COST
        drumstick_discount = min(after_level, ESCROW_DRUMSTICK_DISCOUNT_CENTS)

    final_fee = max(0, after_level - drumstick_discount)
    return FeeBreakdown(
        amount_cents=cents,
        tier_key=tier_key,
        tier_label=tier_label,
        base_fee_cents=base_fee,
        level_discount_rate_pct=100 - multiplier,
        level_discount_cents=level_discount,
        drumsticks_spent=drumsticks_spent,
        drumstick_discount_cents=drumstick_discount,
        final_fee_cents=final_fee,
    )
