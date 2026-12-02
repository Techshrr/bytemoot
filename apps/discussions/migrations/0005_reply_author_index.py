from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("discussions", "0004_public_feed_index"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="reply",
            index=models.Index(fields=["author", "-created_at"], name="idx_reply_author"),
        ),
    ]
