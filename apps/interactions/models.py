from django.conf import settings
from django.db import models


class Bookmark(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    topic = models.ForeignKey("discussions.Topic", on_delete=models.RESTRICT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "interactions_bookmark"
        constraints = [
            models.UniqueConstraint(fields=["user", "topic"], name="unique_bookmark_user_topic"),
        ]
        indexes = [models.Index(fields=["user", "-created_at"], name="idx_bookmark_user_time")]


class TopicFollow(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    topic = models.ForeignKey("discussions.Topic", on_delete=models.RESTRICT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "interactions_topic_follow"
        constraints = [
            models.UniqueConstraint(fields=["user", "topic"], name="unique_topic_follow"),
        ]
        indexes = [models.Index(fields=["user", "-created_at"], name="idx_topic_follow_user")]


class NodeFollow(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.RESTRICT)
    node = models.ForeignKey("nodes.Node", on_delete=models.RESTRICT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "interactions_node_follow"
        constraints = [
            models.UniqueConstraint(fields=["user", "node"], name="unique_node_follow"),
        ]
        indexes = [models.Index(fields=["user", "-created_at"], name="idx_node_follow_user")]
