from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("media", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="asset",
            name="purpose",
            field=models.CharField(
                choices=[("AVATAR", "Avatar"), ("ATTACHMENT", "Attachment")],
                default="ATTACHMENT",
                max_length=24,
            ),
        ),
    ]
