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


def _level_multiplier_pct(level: int, *, lv3_pct: int = 10, lv5_pct: int = 20) -> int:
    lvl = max(0, int(level or 0))
    if lvl >= 5:
        return max(50, 100 - int(lv5_pct))
    if lvl >= 3:
        return max(50, 100 - int(lv3_pct))
    return 100


def calculate_escrow_fee(
    *,
    amount_cents: int,
    payer_level: int = 0,
    use_drumsticks: bool = False,
    policy=None,
) -> FeeBreakdown:
    cents = int(amount_cents)
    if cents < 100:
        raise ValueError("Escrow amount must be at least 100 cents (¥1.00).")

    micro_fee = int(getattr(policy, "micro_fee_cents", 500) if policy else 500)
    std_bps = int(getattr(policy, "standard_rate_bps", 250) if policy else 250)
    std_min = int(getattr(policy, "standard_min_cents", 600) if policy else 600)
    std_max = int(getattr(policy, "standard_max_cents", 5000) if policy else 5000)
    lrg_bps = int(getattr(policy, "large_rate_bps", 200) if policy else 200)
    lrg_min = int(getattr(policy, "large_min_cents", 5000) if policy else 5000)
    lrg_max = int(getattr(policy, "large_max_cents", 18000) if policy else 18000)
    ent_bps = int(getattr(policy, "enterprise_rate_bps", 150) if policy else 150)
    ent_min = int(getattr(policy, "enterprise_min_cents", 18000) if policy else 18000)
    ent_max = int(getattr(policy, "enterprise_max_cents", 30000) if policy else 30000)
    lv3_disc = int(getattr(policy, "lv3_discount_pct", 10) if policy else 10)
    lv5_disc = int(getattr(policy, "lv5_discount_pct", 20) if policy else 20)

    if cents < 20_000:
        tier_key, tier_label = "micro", "小额普惠档"
        base_fee = micro_fee
    elif cents < 200_000:
        tier_key, tier_label = "standard", "常规标准档"
        raw = (cents * std_bps + 5000) // 10000
        base_fee = max(std_min, min(std_max, raw))
    elif cents < 1_000_000:
        tier_key, tier_label = "large", "大额优享档"
        raw = (cents * lrg_bps + 5000) // 10000
        base_fee = max(lrg_min, min(lrg_max, raw))
    else:
        tier_key, tier_label = "enterprise", "超大额封顶档"
        raw = (cents * ent_bps + 5000) // 10000
        base_fee = max(ent_min, min(ent_max, raw))

    multiplier = _level_multiplier_pct(payer_level, lv3_pct=lv3_disc, lv5_pct=lv5_disc)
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
