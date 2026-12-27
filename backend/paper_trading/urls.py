"""
URL routing for the paper_trading app.
"""
from common.enums import ExecutionMode
from django.urls import include, path
from execution.views import SettlementHistoryView
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register(r'sessions', views.PaperSessionViewSet, basename='paper-session')
router.register(r'accounts', views.PaperAccountViewSet, basename='paper-account')
router.register(r'positions', views.PaperPositionViewSet, basename='paper-position')
router.register(r'orders', views.PaperOrderViewSet, basename='paper-order')
router.register(r'trades', views.PaperTradeViewSet, basename='paper-trade')

# Simulated wallet and fund history
router.register(r'portfolios', views.PortfolioViewSet, basename='portfolio')
router.register(r'transactions', views.FundTransactionViewSet, basename='transaction')

urlpatterns = [
    path('settlements/', SettlementHistoryView.as_view(mode=ExecutionMode.PAPER), name='paper-settlements'),
    path('', include(router.urls)),
]
