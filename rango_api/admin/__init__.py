"""A web page to manage your data. Optional: ``rango addadmin`` adds it.

Register models in an app's ``admin.py``::

    from rango_api.admin import ModelAdmin, register

    class ProductAdmin(ModelAdmin):
        list_display = ["name", "price"]
        search_fields = ["name"]

    register(Product, ProductAdmin)
"""
from .options import ModelAdmin, UserAdmin, register

__all__ = ["ModelAdmin", "UserAdmin", "register"]
