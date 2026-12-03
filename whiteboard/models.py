from django.conf import settings
from django.db import models


class Board(models.Model):
    booking = models.OneToOneField("scheduling.Booking", on_delete=models.PROTECT, related_name="board")
    revision = models.PositiveIntegerField(default=0)
    items = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)


class BoardChange(models.Model):
    board = models.ForeignKey(Board, on_delete=models.PROTECT, related_name="changes")
    operation_id = models.UUIDField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    request_hash = models.CharField(max_length=64)
    change = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["board", "operation_id"], name="board_operation_once"),
            models.UniqueConstraint(fields=["board", "revision"], name="board_revision_unique"),
        ]
