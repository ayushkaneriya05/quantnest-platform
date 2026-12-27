from django.urls import path

from .auth_views import (
    ActiveSessionsView,
    BackupCodeVerifyView,
    ConfirmEmailAPIView,
    CSRFTokenView,
    CustomLogoutView,
    CustomPasswordChangeView,
    CustomPasswordResetConfirmView,
    CustomPasswordResetView,
    CustomRegisterView,
    CustomTokenRefreshView,
    LogoutAllView,
    RevokeSessionView,
    TwoFactorVerifyView,
    TwoStepLoginView,
)
from .avatar import AvatarView
from .google_auth import GoogleCallbackView, GoogleCompleteView, GoogleStartView
from .views import (
    AccountDeactivateView,
    AccountDeleteView,
    AccountPreflightView,
    BackupCodesListView,
    BackupCodesRegenerateView,
    DeleteAvatarView,
    Get2FAStatusView,
    ResendVerificationEmailView,
    TOTPCreateView,
    TOTPDisableView,
    TOTPVerifyView,
    UserProfileView,
)

# Explicit, hardened auth surface only. Never mount wildcard dj_rest_auth or allauth
# HTML URL includes, which allow trailing-slash shadowing and session-based 2FA bypasses.
urlpatterns = [
    # Auth
    path("auth/csrf/", CSRFTokenView.as_view(), name="auth-csrf"),
    path("auth/login/", TwoStepLoginView.as_view(), name="login"),
    path("auth/verify-2fa/", TwoFactorVerifyView.as_view(), name="otp-verify"),
    path("auth/registration/", CustomRegisterView.as_view(), name="custom_register"),
    path("auth/registration/verify-email/", ConfirmEmailAPIView.as_view(), name="rest_verify_email"),
    path("auth/registration/resend-email/", ResendVerificationEmailView.as_view(), name="resend-email"),
    path("auth/token/refresh/", CustomTokenRefreshView.as_view(), name="token_refresh"),
    path("auth/password/reset/", CustomPasswordResetView.as_view(), name="rest_password_reset"),
    path("auth/password/reset/confirm/", CustomPasswordResetConfirmView.as_view(), name="rest_password_reset_confirm"),
    path("auth/password/change/", CustomPasswordChangeView.as_view(), name="rest_password_change"),
    path("auth/logout/", CustomLogoutView.as_view(), name="rest_logout"),
    path("auth/google/start/", GoogleStartView.as_view(), name="google_oauth_start"),
    path("auth/google/callback/", GoogleCallbackView.as_view(), name="google_oauth_callback"),
    path("auth/google/complete/", GoogleCompleteView.as_view(), name="google_oauth_complete"),
    path("auth/2fa/status/", Get2FAStatusView.as_view(), name="get-2fa-status"),
    path("auth/sessions/", ActiveSessionsView.as_view(), name="active-sessions"),
    path("auth/sessions/<int:pk>/", RevokeSessionView.as_view(), name="revoke-session"),
    path("auth/logout-all/", LogoutAllView.as_view(), name="logout-all"),
    # 2FA management
    path("2fa/create/", TOTPCreateView.as_view(), name="2fa-create"),
    path("2fa/verify/", TOTPVerifyView.as_view(), name="2fa-verify"),
    path("2fa/disable/", TOTPDisableView.as_view(), name="2fa-disable"),
    path("2fa/backup-codes/", BackupCodesListView.as_view(), name="backup-codes-list"),
    path("2fa/backup-codes/regenerate/", BackupCodesRegenerateView.as_view(), name="backup-codes-regenerate"),
    path("2fa/backup-codes/verify/", BackupCodeVerifyView.as_view(), name="backup-code-verify"),
    # Profile
    path("profile/", UserProfileView.as_view(), name="user_profile"),
    path("avatar/", AvatarView.as_view(), name="avatar-content"),
    path("avatar/delete/", DeleteAvatarView.as_view(), name="avatar-delete"),
    # Account management
    path("account/preflight/", AccountPreflightView.as_view(), name="account-preflight"),
    path("account/deactivate/", AccountDeactivateView.as_view(), name="account-deactivate"),
    path("account/", AccountDeleteView.as_view(), name="account-delete"),
]
