from enum import IntEnum

from tortoise import fields, models

from rango_api.auth.models import AbstractUser


class User(AbstractUser):
    class Meta:
        table = "users"


class Size(IntEnum):
    SMALL = 1
    LARGE = 2


class Label(models.Model):
    code = fields.CharField(max_length=20, primary_key=True)

    def __str__(self):
        return self.code


class Shelf(models.Model):
    id = fields.IntField(primary_key=True)
    name = fields.CharField(max_length=50, unique=True)
    parent = fields.ForeignKeyField("models.Shelf", related_name="children", null=True)

    def __str__(self):
        return self.name


class Item(models.Model):
    private_fields = ("secret",)

    id = fields.UUIDField(primary_key=True)
    name = fields.CharField(max_length=50)
    nickname = fields.CharField(max_length=50, null=True, unique=True)
    notes = fields.TextField(default="")
    secret = fields.CharField(max_length=50, default="hush-hush")
    price = fields.DecimalField(max_digits=6, decimal_places=2, default="1.50")
    size = fields.IntEnumField(Size, default=Size.SMALL)
    in_stock = fields.BooleanField(default=True)
    checked = fields.BooleanField(null=True)
    details = fields.JSONField(null=True)
    released = fields.DatetimeField(null=True)
    day = fields.DateField(null=True)
    wait = fields.TimeDeltaField(null=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    shelf = fields.ForeignKeyField("models.Shelf", related_name="items")
    labels = fields.ManyToManyField("models.Label", related_name="items")

    @property
    def shout(self):
        return self.name.upper()


class Part(models.Model):
    id = fields.IntField(primary_key=True)
    item = fields.ForeignKeyField("models.Item", related_name="parts")


class Receipt(models.Model):
    id = fields.IntField(primary_key=True)
    shelf = fields.ForeignKeyField(
        "models.Shelf", related_name="receipts", on_delete=fields.RESTRICT
    )
