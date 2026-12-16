"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from .views import health

urlpatterns = [
    path('v1/', include('debates.urls')),
    path('v1/', include('engagement.urls')),
    path('v1/', include('accounts.urls')),
    path('v1/', include('economy.urls')),
    path('v1/', include('moderation.urls')),
    path('v1/data/', include('datasales.urls')),
    path('v1/', include('datasales.public_urls')),
    # 공유·검색용 토론 이야기 페이지. CloudFront가 yeongup.shop/s/* 를 여기로 보낸다.
    path('s/', include('datasales.share_urls')),
    path('health/', health, name='health'),
    path('admin/', admin.site.urls),
]
