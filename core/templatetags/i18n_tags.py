from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def t(context, en_text: str, bn_text: str = '') -> str:
    """
    Return Bangla text when active site language is 'bn', otherwise English.
    Usage: {% load i18n_tags %} ... {% t "View Plans" "প্ল্যান দেখুন" %}
    """
    if context.get('IS_BN') and bn_text:
        return bn_text
    return en_text
