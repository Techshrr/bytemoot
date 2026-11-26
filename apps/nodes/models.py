from django.db import models

SLUG_PATTERN = r"^[a-z0-9]+([_-][a-z0-9]+)*$"


class Group(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE"
        HIDDEN = "HIDDEN"

    slug = models.SlugField(max_length=48, unique=True)
    name = models.CharField(max_length=60)
    sort_order = models.IntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nodes_group"
        indexes = [
            models.Index(fields=["status", "sort_order", "id"], name="idx_group_status_order")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(slug__regex=SLUG_PATTERN), name="nodes_group_slug_format"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["ACTIVE", "HIDDEN"]), name="nodes_group_status_valid"
            ),
        ]


class Node(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE"
        READ_ONLY = "READ_ONLY"
        HIDDEN = "HIDDEN"

    group = models.ForeignKey(Group, on_delete=models.RESTRICT, related_name="nodes")
    slug = models.SlugField(max_length=48, unique=True)
    name = models.CharField(max_length=80)
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nodes_node"
        indexes = [
            models.Index(fields=["group", "status", "sort_order"], name="idx_node_group_order")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(slug__regex=SLUG_PATTERN), name="nodes_node_slug_format"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["ACTIVE", "READ_ONLY", "HIDDEN"]),
                name="nodes_node_status_valid",
            ),
        ]


class NodeSlugAlias(models.Model):
    slug = models.SlugField(max_length=48, primary_key=True)
    node = models.ForeignKey(Node, on_delete=models.RESTRICT, related_name="slug_aliases")

    class Meta:
        db_table = "nodes_node_slug_alias"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(slug__regex=SLUG_PATTERN), name="nodes_alias_slug_format"
            ),
        ]
