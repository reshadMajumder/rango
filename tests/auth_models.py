from tortoise import fields, models

from rango_api.auth.models import AbstractUser


class User(AbstractUser):
    class Meta:
        table = "users"


class Document(models.Model):
    id = fields.IntField(primary_key=True)
    title = fields.CharField(max_length=50)
    owner = fields.ForeignKeyField("models.User", related_name="documents")
