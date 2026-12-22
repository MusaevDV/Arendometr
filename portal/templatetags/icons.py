from django import template
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def icon(name, extra_class=""):
    """Inline SVG из общего спрайта templates/includes/icons.html."""
    return format_html(
        '<svg class="ui-icon {}" aria-hidden="true" focusable="false">'
        '<use href="#i-{}"></use></svg>',
        extra_class,
        name,
    )
