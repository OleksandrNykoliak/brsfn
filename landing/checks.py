from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, Tags, register


@register(Tags.urls)
def check_public_origin(app_configs, **kwargs):
    parsed = urlsplit(settings.PUBLIC_SITE_URL)
    if (parsed.scheme not in ('https', 'http') or not parsed.netloc or parsed.path or
            parsed.query or parsed.fragment or parsed.username or parsed.password):
        return [Error('BORISTENE_SITE_URL must be an HTTP(S) origin without a path, credentials, query or fragment.',
                      id='landing.E001')]
    return []
