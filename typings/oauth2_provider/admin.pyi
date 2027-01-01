# Only the admin classes that apps.partners.admin subclasses.
from typing import Any

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

class ApplicationAdmin(admin.ModelAdmin[Any]): ...

class AccessTokenAdmin(admin.ModelAdmin[Any]):
    def revoke_tokens(self, request: HttpRequest, queryset: QuerySet[Any]) -> None: ...

class RefreshTokenAdmin(admin.ModelAdmin[Any]):
    def revoke_tokens(self, request: HttpRequest, queryset: QuerySet[Any]) -> None: ...

class GrantAdmin(admin.ModelAdmin[Any]): ...
class IDTokenAdmin(admin.ModelAdmin[Any]): ...
