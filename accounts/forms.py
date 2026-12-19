"""Формы управления сотрудниками собственника."""

from django import forms
from django.contrib.auth import get_user_model
from django.utils.crypto import get_random_string

from buildings.models import Building

from .models import OwnerMembership
from .permissions import PERMISSION_CHOICES, ROLE_DEFAULT_PERMISSIONS


def _owner_buildings(owner):
    if owner is None:
        return Building.objects.none()
    return Building.objects.filter(landlord=owner).order_by("name")


class OwnerMembershipForm(forms.ModelForm):
    permissions = forms.MultipleChoiceField(
        label="Права",
        choices=PERMISSION_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    buildings = forms.ModelMultipleChoiceField(
        label="Доступные здания",
        queryset=Building.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = OwnerMembership
        fields = ("role", "permissions", "buildings")

    def __init__(self, *args, owner=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner or getattr(self.instance, "owner", None)
        self.fields["buildings"].queryset = _owner_buildings(self.owner)
        if self.instance.pk and not self.is_bound:
            self.fields["permissions"].initial = sorted(
                self.instance.effective_permissions()
            )

    def clean(self):
        cleaned = super().clean()
        role = cleaned.get("role")
        if (
            self.instance.pk
            and self.instance.is_owner
            and role
            and role != OwnerMembership.Role.OWNER
            and not OwnerMembership.objects.filter(
                owner=self.owner, role=OwnerMembership.Role.OWNER
            )
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            self.add_error(
                "role", "В контуре должен остаться хотя бы один владелец."
            )
        if role and role != OwnerMembership.Role.OWNER and not cleaned.get("buildings"):
            self.add_error("buildings", "Выберите хотя бы одно здание для сотрудника.")
        return cleaned

    def save(self, commit=True):
        membership = super().save(commit=False)
        if membership.is_owner:
            membership.permissions = []
        else:
            membership.permissions = list(self.cleaned_data.get("permissions") or [])
        if commit:
            membership.save()
            self.save_m2m()
            if membership.is_owner:
                membership.buildings.clear()
        return membership


class TeamCreateForm(forms.Form):
    last_name = forms.CharField(label="Фамилия", max_length=150, required=False)
    first_name = forms.CharField(label="Имя", max_length=150, required=False)
    email = forms.EmailField(
        label="Email (логин)",
        max_length=150,
        help_text="Сотрудник будет входить в систему по этому email.",
    )
    role = forms.ChoiceField(
        label="Роль",
        choices=OwnerMembership.Role.choices,
        initial=OwnerMembership.Role.MANAGER,
    )
    permissions = forms.MultipleChoiceField(
        label="Права",
        choices=PERMISSION_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    buildings = forms.ModelMultipleChoiceField(
        label="Доступные здания",
        queryset=Building.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner
        self.fields["buildings"].queryset = _owner_buildings(owner)
        if not self.is_bound:
            self.initial.setdefault(
                "role", OwnerMembership.Role.MANAGER
            )
            self.initial.setdefault(
                "permissions",
                sorted(ROLE_DEFAULT_PERMISSIONS[OwnerMembership.Role.MANAGER]),
            )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        User = get_user_model()
        exists = User.objects.filter(username__iexact=email).exists() or User.objects.filter(
            email__iexact=email
        ).exists()
        if exists:
            raise forms.ValidationError("Пользователь с таким email уже существует.")
        return email

    def clean(self):
        cleaned = super().clean()
        role = cleaned.get("role")
        if role and role != OwnerMembership.Role.OWNER and not cleaned.get("buildings"):
            self.add_error("buildings", "Выберите хотя бы одно здание для сотрудника.")
        return cleaned

    def save(self):
        User = get_user_model()
        email = self.cleaned_data["email"]
        password = get_random_string(12)
        user = User(
            username=email,
            email=email,
            first_name=self.cleaned_data.get("first_name", ""),
            last_name=self.cleaned_data.get("last_name", ""),
            role=User.Role.LANDLORD,
        )
        user.set_password(password)
        user.save()
        role = self.cleaned_data["role"]
        membership = OwnerMembership.objects.create(
            user=user,
            owner=self.owner,
            role=role,
            permissions=[] if role == OwnerMembership.Role.OWNER else list(
                self.cleaned_data.get("permissions") or []
            ),
        )
        if role != OwnerMembership.Role.OWNER:
            membership.buildings.set(self.cleaned_data.get("buildings") or [])
        return user, password
