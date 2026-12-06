from django.conf import settings
from django.db import models


class TradeListing(models.Model):
    class TradeMode(models.TextChoices):
        DIRECT = "DIRECT", "自主直接交易"
        MANDATORY_ESCROW = "MANDATORY_ESCROW", "强制担保交易"
        OPTIONAL_ESCROW = "OPTIONAL_ESCROW", "支持站内担保"

    class Currency(models.TextChoices):
        CNY = "CNY", "人民币 (¥)"
        USD = "USD", "美元 ($)"

    class DeliveryType(models.TextChoices):
        ORIGINAL_EMAIL = "ORIGINAL_EMAIL", "带原邮交付"
        ACCOUNT_PUSH = "ACCOUNT_PUSH", "商家站内 Push"
        ACCOUNT_HANDOVER = "ACCOUNT_HANDOVER", "改密交付"
        SHARED_SLOT = "SHARED_SLOT", "拼车位合租"
        OTHER = "OTHER", "其他约定方式"

    topic = models.OneToOneField(
        "discussions.Topic",
        primary_key=True,
        on_delete=models.RESTRICT,
        related_name="trade_listing",
    )
    trade_mode = models.CharField(
        max_length=24,
        choices=TradeMode,
        default=TradeMode.OPTIONAL_ESCROW,
        db_default=TradeMode.OPTIONAL_ESCROW,
    )
    price_cents = models.PositiveIntegerField(default=0, db_default=0)
    currency = models.CharField(
        max_length=8,
        choices=Currency,
        default=Currency.CNY,
        db_default=Currency.CNY,
    )
    delivery_type = models.CharField(
        max_length=24,
        choices=DeliveryType,
        default=DeliveryType.OTHER,
        db_default=DeliveryType.OTHER,
    )
    escrow_required_reason = models.CharField(max_length=120, default="", db_default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "escrow_trade_listing"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    trade_mode__in=["DIRECT", "MANDATORY_ESCROW", "OPTIONAL_ESCROW"]
                ),
                name="escrow_listing_mode_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(currency__in=["CNY", "USD"]),
                name="escrow_listing_currency_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    delivery_type__in=[
                        "ORIGINAL_EMAIL",
                        "ACCOUNT_PUSH",
                        "ACCOUNT_HANDOVER",
                        "SHARED_SLOT",
                        "OTHER",
                    ]
                ),
                name="escrow_listing_delivery_valid",
            ),
        ]

    @property
    def price_display(self) -> str:
        if not self.price_cents:
            return "面议 / 见正文"
        symbol = "$" if self.currency == self.Currency.USD else "¥"
        major = self.price_cents / 100
        if self.price_cents % 100 == 0:
            return f"{symbol}{int(major):,}"
        return f"{symbol}{major:,.2f}"


class EscrowOrder(models.Model):
    class Status(models.TextChoices):
        PENDING_ACCEPT = "PENDING_ACCEPT", "待卖家确认"
        AWAITING_DEPOSIT = "AWAITING_DEPOSIT", "待托管付款"
        FUNDED = "FUNDED", "资金已托管"
        DELIVERED = "DELIVERED", "已交付验机中"
        COMPLETED = "COMPLETED", "已放款成交"
        DISPUTED = "DISPUTED", "争议仲裁中"
        REFUNDED = "REFUNDED", "已退款关闭"
        CANCELLED = "CANCELLED", "已取消"

    class FeePayer(models.TextChoices):
        BUYER = "BUYER", "买家承担"
        SELLER = "SELLER", "卖家承担"
        SPLIT = "SPLIT", "双方各担 50%"

    ACTIVE_STATUSES = (
        Status.PENDING_ACCEPT,
        Status.AWAITING_DEPOSIT,
        Status.FUNDED,
        Status.DELIVERED,
        Status.DISPUTED,
    )

    order_no = models.CharField(max_length=32, unique=True)
    topic = models.ForeignKey(
        "discussions.Topic",
        on_delete=models.RESTRICT,
        related_name="escrow_orders",
    )
    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="escrow_sales",
    )
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="escrow_purchases",
    )
    arbiter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="escrow_arbitrations",
    )
    amount_cents = models.PositiveIntegerField()
    base_fee_cents = models.PositiveIntegerField(default=0, db_default=0)
    discount_cents = models.PositiveIntegerField(default=0, db_default=0)
    drumstick_discount_cents = models.PositiveIntegerField(default=0, db_default=0)
    drumsticks_spent = models.PositiveIntegerField(default=0, db_default=0)
    fee_cents = models.PositiveIntegerField(default=0, db_default=0)
    fee_payer = models.CharField(
        max_length=16,
        choices=FeePayer,
        default=FeePayer.BUYER,
        db_default=FeePayer.BUYER,
    )
    status = models.CharField(
        max_length=24,
        choices=Status,
        default=Status.PENDING_ACCEPT,
        db_default=Status.PENDING_ACCEPT,
    )
    inspection_hours = models.PositiveSmallIntegerField(default=24, db_default=24)
    delivery_summary = models.CharField(max_length=300, default="", db_default="")
    dispute_reason = models.CharField(max_length=500, default="", db_default="")
    resolution_note = models.CharField(max_length=500, default="", db_default="")
    violator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="escrow_violations",
    )
    version = models.PositiveIntegerField(default=1, db_default=1)
    expires_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "escrow_order"
        indexes = [
            models.Index(fields=["topic", "status", "-created_at"], name="idx_escrow_topic_status"),
            models.Index(fields=["buyer", "-created_at"], name="idx_escrow_buyer"),
            models.Index(fields=["seller", "-created_at"], name="idx_escrow_seller"),
            models.Index(fields=["violator", "-updated_at"], name="idx_escrow_violator"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(seller=models.F("buyer")),
                name="escrow_distinct_parties",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gte=100),
                name="escrow_amount_min_100",
            ),
            models.CheckConstraint(
                condition=models.Q(inspection_hours__gte=1, inspection_hours__lte=168),
                name="escrow_inspection_range",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name="escrow_version_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=[
                        "PENDING_ACCEPT",
                        "AWAITING_DEPOSIT",
                        "FUNDED",
                        "DELIVERED",
                        "COMPLETED",
                        "DISPUTED",
                        "REFUNDED",
                        "CANCELLED",
                    ]
                ),
                name="escrow_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(fee_payer__in=["BUYER", "SELLER", "SPLIT"]),
                name="escrow_fee_payer_valid",
            ),
        ]

    @property
    def amount_display(self) -> str:
        return f"¥{self.amount_cents / 100:,.2f}"

    @property
    def fee_display(self) -> str:
        return f"¥{self.fee_cents / 100:,.2f}"

    @property
    def discount_display(self) -> str:
        return f"¥{self.discount_cents / 100:,.2f}"

    @property
    def drumstick_discount_display(self) -> str:
        return f"¥{self.drumstick_discount_cents / 100:,.2f}"


class EscrowEvent(models.Model):
    class Action(models.TextChoices):
        CREATED = "CREATED", "发起担保"
        ACCEPTED = "ACCEPTED", "卖家确认"
        DEPOSIT_CONFIRMED = "DEPOSIT_CONFIRMED", "托管到账"
        DELIVERED = "DELIVERED", "确认交付"
        COMPLETED = "COMPLETED", "确认放款"
        DISPUTED = "DISPUTED", "发起争议"
        ARBITRATED_RELEASE = "ARBITRATED_RELEASE", "仲裁放款"
        ARBITRATED_REFUND = "ARBITRATED_REFUND", "仲裁退款"
        CANCELLED = "CANCELLED", "取消关闭"

    order = models.ForeignKey(
        EscrowOrder,
        on_delete=models.RESTRICT,
        related_name="events",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.RESTRICT,
        related_name="+",
    )
    action = models.CharField(max_length=32, choices=Action)
    from_status = models.CharField(max_length=24, default="", db_default="")
    to_status = models.CharField(max_length=24)
    note = models.CharField(max_length=500, default="", db_default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "escrow_event"
        indexes = [
            models.Index(fields=["order", "created_at", "id"], name="idx_escrow_event_order"),
        ]
