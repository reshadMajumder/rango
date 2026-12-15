"""Users, login tokens and login endpoints. Optional.

``rango startproject --with-users`` or ``rango addusers`` sets this up: it adds
``"rango_api.auth"`` to INSTALLED_APPS, a ``User`` model of your own that extends
``rango_api.auth.models.AbstractUser``, and the login URLs. Nothing in the rest of
the framework imports this package unless a project uses it.
"""
