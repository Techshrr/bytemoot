from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("discussions", "0005_reply_author_index"),
    ]

    operations = [
        migrations.AddField(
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
                ],
                db_default="DISCUSSION",
                default="DISCUSSION",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="topic",
            name="resolution_status",
            field=models.CharField(
                choices=[
                    ("OPEN", "进行中"),
                    ("IN_PROGRESS", "交易中"),
                    ("COMPLETED", "已成交"),
                    ("SOLVED", "已解决"),
                ],
                db_default="OPEN",
                default="OPEN",
                max_length=16,
            ),
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    kind__in=[
                        "DISCUSSION",
                        "BENCHMARK",
                        "ROUTE",
                        "GUIDE",
                        "HELP",
                        "TRADE_SELL",
                        "TRADE_BUY",
                        "TRADE_GROUP",
                    ]
                ),
                name="topic_kind_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="topic",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    resolution_status__in=[
                        "OPEN",
                        "IN_PROGRESS",
                        "COMPLETED",
                        "SOLVED",
                    ]
                ),
                name="topic_resolution_status_valid",
            ),
        ),
    ]
