from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("discussions", "0008_topic_read_permission"),
    ]

    operations = [
        migrations.AlterField(
            model_name="topic",
            name="kind",
            field=models.CharField(
                choices=[
                    ("DISCUSSION", "讨论"),
                    ("BENCHMARK", "测评/跑分"),
                    ("ROUTE", "线路/探针"),
                    ("GUIDE", "教程"),
                    ("HELP", "求助"),
                    ("TRADE_SELL", "出售"),
                    ("TRADE_BUY", "求购"),
                    ("TRADE_GROUP", "拼车"),
                    ("PROMO", "推广"),
                    ("LOTTERY", "抽奖"),
                ],
                db_default="DISCUSSION",
                default="DISCUSSION",
                max_length=16,
            ),
        ),
        migrations.RemoveConstraint(
            model_name="topic",
            name="topic_kind_valid",
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "kind__in",
                        [
                            "DISCUSSION",
                            "BENCHMARK",
                            "ROUTE",
                            "GUIDE",
                            "HELP",
                            "TRADE_SELL",
                            "TRADE_BUY",
                            "TRADE_GROUP",
                            "PROMO",
                            "LOTTERY",
                        ],
                    )
                ),
                name="topic_kind_valid",
            ),
        ),
    ]
