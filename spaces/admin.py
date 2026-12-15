from django.contrib import admin

from .models import Space, SpaceInvite, SpaceMember

admin.site.register(Space)
admin.site.register(SpaceMember)
admin.site.register(SpaceInvite)
