from allauth.account.adapter import DefaultAccountAdapter
from django.conf import settings


class CustomAccountAdapter(DefaultAccountAdapter):
    """Custom adapter injecting FRONTEND_URL and routing verification through React."""

    def get_email_confirmation_url(self, request, emailconfirmation):
        return f"{settings.FRONTEND_URL.rstrip('/')}/verify-email/{emailconfirmation.key}"

    def send_mail(self, template_prefix, email, context):
        context["frontend_url"] = settings.FRONTEND_URL
        super().send_mail(template_prefix, email, context)
