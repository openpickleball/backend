# Only the Application form, which apps.partners.admin subclasses.
from typing import Any

from django import forms

class ApplicationForm(forms.ModelForm[Any]):
    # Django's BaseModelForm runs the model's validation here; django-stubs
    # leaves it out.
    def _post_clean(self) -> None: ...
