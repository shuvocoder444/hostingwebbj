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


_NOTICE_PHRASE_MAP = [
    (
        "Valued customers, please use accurate information; otherwise, your service may be terminated.",
        "সম্মানিত গ্রাহক, অনুগ্রহ করে সঠিক তথ্য ব্যবহার করুন; অন্যথায় আপনার সার্ভিস বাতিল হতে পারে।",
    ),
    (
        "Illegal websites (Betting, MLM, Phishing, Pornography) are strictly prohibited.",
        "অবৈধ ওয়েবসাইট (বেটিং, এমএলএম, ফিশিং, পর্নোগ্রাফি) সম্পূর্ণরূপে নিষিদ্ধ।",
    ),
    (
        "Violation of terms will lead to service termination without notice and no refunds will be provided.",
        "শর্তাবলী ভঙ্গ করলে কোনো নোটিশ ছাড়াই সার্ভিস বাতিল করা হবে এবং কোনো রিফান্ড দেওয়া হবে না।",
    ),
]


@register.simple_tag(takes_context=True)
def translate_notice(context, text: str) -> str:
    """Translate sitewide notice bar text to Bangla when IS_BN is active."""
    if not text:
        return ""
    if "||" in text:
        en_part, bn_part = text.split("||", 1)
        return bn_part.strip() if context.get('IS_BN') else en_part.strip()
    if not context.get('IS_BN'):
        return text
    translated = text
    for en_phrase, bn_phrase in _NOTICE_PHRASE_MAP:
        if en_phrase in translated:
            translated = translated.replace(en_phrase, bn_phrase)
    return translated
