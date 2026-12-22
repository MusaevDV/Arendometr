from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from .access import get_membership, tenant_for_user
from .forms import ProfileForm


@login_required
def profile(request):
    user = request.user
    form = ProfileForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        old_username = user.username
        user = form.save()
        membership = getattr(user, "tenant_membership", None)
        if membership is not None and membership.phone != user.phone:
            membership.phone = user.phone
            membership.save(update_fields=["phone", "updated_at"])
        messages.success(request, "Профиль сохранён.")
        if user.username != old_username:
            messages.info(
                request,
                f"Логин изменён вместе с email: {user.username}.",
            )
        return redirect("profile")

    tenant = tenant_for_user(user)
    owner_membership = get_membership(user)
    if tenant is not None:
        base_template = "base.html"
        back_url = "portal:dashboard"
        role_label = "Арендатор"
    elif owner_membership is not None:
        base_template = "manage/base.html"
        back_url = "manage:dashboard"
        role_label = owner_membership.get_role_display()
    else:
        base_template = "base.html"
        back_url = ""
        role_label = ""
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
            "base_template": base_template,
            "back_url": back_url,
            "role_label": role_label,
            "section": "profile",
        },
    )
