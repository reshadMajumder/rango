from enum import Enum

from tortoise import fields, models


class Color(str, Enum):
    RED = "red"
    BLUE = "blue"


class User(models.Model):
    id = fields.IntField(primary_key=True)
    name = fields.CharField(max_length=20, unique=True)
    password_hash = fields.CharField(max_length=100, default="unset")
    is_admin = fields.BooleanField(default=False)


class Tag(models.Model):
    id = fields.IntField(primary_key=True)
    label = fields.CharField(max_length=20)


class Note(models.Model):
    id = fields.IntField(primary_key=True)
    text = fields.CharField(max_length=50)
    pinned = fields.BooleanField(default=False)
    color = fields.CharEnumField(Color, default=Color.RED)
    external_id = fields.CharField(max_length=20, null=True)
    price = fields.DecimalField(max_digits=6, decimal_places=2, null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    owner = fields.ForeignKeyField("models.User", related_name="notes")
    tags = fields.ManyToManyField("models.Tag", related_name="notes")


class Profile(models.Model):
    id = fields.UUIDField(primary_key=True)
    user = fields.OneToOneField(
        "models.User", related_name="profile", on_delete=fields.RESTRICT
    )
    meta = fields.JSONField(null=True)
