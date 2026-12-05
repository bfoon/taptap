"""{% community_teaser %} — the latest TapTap news and lively posts on the Overview and the partner home pages."""
from django import template

register = template.Library()


@register.inclusion_tag('core/community/_teaser.html', takes_context=True)
def community_teaser(context):
    request = context.get('request')
    data = None
    try:
        from ..community import teaser
        data = teaser(getattr(request, 'user', None))
    except Exception:
        data = None
    return {'t': data}


@register.filter
def cm_ago(t):
    """'just now', '5 min ago', '3 h ago', 'yesterday', '4 days ago', then the date."""
    from django.utils import timezone
    if not t:
        return ''
    s = (timezone.now() - t).total_seconds()
    if s < 60:
        return 'just now'
    if s < 3600:
        return f'{int(s // 60)} min ago'
    if s < 86400:
        return f'{int(s // 3600)} h ago'
    if s < 2 * 86400:
        return 'yesterday'
    if s < 7 * 86400:
        return f'{int(s // 86400)} days ago'
    return timezone.localtime(t).strftime('%d %b %Y' if s > 300 * 86400 else '%d %b')
