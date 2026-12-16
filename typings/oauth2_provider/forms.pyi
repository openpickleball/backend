# Only the Application form, which apps.partners.admin subclasses.
from typing import Any

from django import forms

class ApplicationForm(forms.ModelForm[Any]): ...
