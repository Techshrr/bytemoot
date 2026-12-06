from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0008_login_code"),
    ]

    operations = [
        migrations.AddField(
            model_name="profile",
            name="avatar_seed",
            field=models.PositiveIntegerField(db_default=0, default=0),
        ),
        migrations.AddConstraint(
            model_name="profile",
            constraint=models.CheckConstraint(
                condition=models.Q(("avatar_seed__gte", 0)),
                name="profile_avatar_seed_nonneg",
            ),
        ),
    ]
