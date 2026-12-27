"""
URL configuration for the common app.
"""
from django.urls import path

from .choices import choices
from .enums_view import enum_choices

urlpatterns = [
    path('enums/', enum_choices, name='enum-choices'),
    path('choices/', choices, name='dropdown-choices'),
]
