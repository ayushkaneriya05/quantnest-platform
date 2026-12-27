"""
URL configuration for the strategies app.
"""
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .public_views import SharedStrategyCloneView, SharedStrategyView
from .views import StrategyTagViewSet, StrategyViewSet

# Standard router
router = DefaultRouter()
router.register(r'strategies', StrategyViewSet, basename='strategy')
router.register(r'tags', StrategyTagViewSet, basename='strategy-tag')

urlpatterns = [
    path('shared/<int:pk>/', SharedStrategyView.as_view(), name='shared-strategy'),
    path('shared/<int:pk>/clone/', SharedStrategyCloneView.as_view(), name='shared-strategy-clone'),
    path('', include(router.urls)),
]
