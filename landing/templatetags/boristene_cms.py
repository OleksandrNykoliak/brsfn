"""Request-scoped CMS template tags. Original text/assets remain usable before migrations."""
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from django import template
from django.urls import translate_url
from django.utils.translation import get_language, override

from landing.localization import italian_catalog, client_messages
from django.conf import settings
from django.db.utils import DatabaseError
from django.templatetags.static import static

from landing.models import SiteIdentity, SiteLink, SiteMedia, SiteText

register = template.Library()


@register.simple_tag(takes_context=True)
def seo_metadata(context):
    from django.utils.text import Truncator
    from django.utils.html import strip_tags
    for variable, body in [('event', 'description'), ('meeting', 'report'), ('edition', 'description'), ('project', 'short_description')]:
        item = context.get(variable)
        if item is not None:
            title = item.localized.title or context['project'].localized.title
            if variable == 'edition':
                title += f' — {item.year}'
            description = getattr(item.localized, body) or title
            return {'title': title + ' | Boristene', 'description': Truncator(strip_tags(description)).chars(160)}
    name = context['request'].resolver_match.view_name
    keys = {
        'homeview': ('homepage.t0001', 'homepage.t0002'),
        'projects': ('landing.projects.t0001', 'landing.projects.t0002'),
        'about': ('landing.about.t0001', 'base.meta-description'),
        'join': ('landing.join.t0001', 'base.meta-description'),
        'support': ('landing.support.t0001', 'landing.support.t0002'),
        'archive': ('landing.archive.title', 'landing.archive.description'),
        'privacy-policy': ('landing.privacy.title', 'landing.privacy.description'),
    }
    title_key, description_key = keys.get(name, ('base.t0002', 'base.meta-description'))
    return {'title': cms_text(context, title_key), 'description': cms_text(context, description_key)}


@register.simple_tag
def youtube_id(value):
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
    except ValueError:
        return ''
    if host in ('www.youtube.com', 'youtube.com', 'www.youtube-nocookie.com'):
        identifier = parse_qs(parsed.query).get('v', [''])[0]
        if parsed.path.startswith('/embed/'):
            identifier = parsed.path.split('/')[2]
    elif host == 'youtu.be':
        identifier = parsed.path.strip('/')
    else:
        return ''
    return identifier if re.fullmatch(r'[A-Za-z0-9_-]{11}', identifier) else ''


@register.simple_tag
def youtube_links(text):
    return list(dict.fromkeys(value for value in re.findall(r'https://[^\s<>]+', text or '') if youtube_id(value)))


@register.simple_tag
def native_video_links(text):
    from landing.models import Activity
    result = []
    for value in re.findall(r'https?://[^\s<>]+', text or ''):
        try:
            path = urlsplit(value).path
        except ValueError:
            continue
        if not re.fullmatch(r'/media/legacy/[a-f0-9]{20}\.mp4', path):
            continue
        record = Activity.objects.filter(link__endswith=path).first()
        if record is None:
            continue
        alternate = SiteLink.objects.filter(key='legacy.video.webm.' + Path(path).stem).first()
        try:
            webm = urlsplit(alternate.url).path if alternate else ''
        except ValueError:
            webm = ''
        result.append({'src':path, 'poster':record.image.url if record and record.image else '',
                       'webm':webm if re.fullmatch(r'/media/legacy/[a-f0-9]{20}\.webm',webm) else '',
                       'title':record.localized.title if record else ''})
    return result


@register.filter
def report_text(value):
    lines = []
    for line in (value or '').splitlines():
        text = line.strip()
        if text.startswith(('https://','http://')):
            try:
                if youtube_id(text) or re.fullmatch(r'/media/legacy/[a-f0-9]{20}\.mp4', urlsplit(text).path):
                    continue
            except ValueError:
                pass
        lines.append(line)
    return '\n'.join(lines).strip()

@lru_cache(maxsize=1)
def _defaults():
    path = Path(__file__).resolve().parent.parent / 'cms_defaults.json'
    with path.open(encoding='utf-8') as handle:
        return json.load(handle)


def _records(context, kind):
    # No cross-request content caching: every save is immediately visible.
    request = context.get('request')
    if request is not None:
        store = getattr(request, '_boristene_cms_cache', None)
        if store is None:
            store = {}
            request._boristene_cms_cache = store
    else:
        store = context.render_context.setdefault(_RENDER_KEY, {})
    if kind not in store:
        model = {'texts': SiteText, 'media': SiteMedia, 'links': SiteLink, 'identity': SiteIdentity}[kind]
        try:
            if kind == 'identity':
                store[kind] = model.objects.filter(pk=1).first()
            else:
                store[kind] = {entry.key: entry for entry in model.objects.all()}
        except DatabaseError:
            # Before running migrate, pages still render with original material.
            store[kind] = None if kind == 'identity' else {}
    return store[kind]

_RENDER_KEY = object()


def _safe_link(url):
    if not url or any(ch in url for ch in ('\n', '\r', '\x00')):
        return False
    if url.startswith('//'):
        return False
    scheme = urlsplit(url).scheme.lower()
    return scheme in ('https', 'http', 'mailto', 'tel') or url.startswith(('/', '#'))


@register.simple_tag(takes_context=True)
def cms_text(context, key):
    item = _records(context, 'texts').get(key)
    if item is not None:
        return item.translated('text')
    original = _defaults()['texts'].get(key, {}).get('value', '')
    return _defaults()['texts'].get(key, {}).get('value_it', italian_catalog().get(original, original)) if get_language() == 'it' else original


@register.simple_tag(takes_context=True)
def cms_image(context, key):
    item = _records(context, 'media').get(key)
    fallback = _defaults()['media'].get(key, {}).get('value', '')
    if item is not None:
        if item.image:
            try:
                return item.image.url
            except (ValueError, OSError):
                pass
        if item.external_url and _safe_link(item.external_url):
            return item.external_url
        fallback = item.fallback or fallback
    if fallback.startswith(('https://', 'http://')):
        return fallback
    return static(fallback) if fallback else ''


@register.simple_tag(takes_context=True)
def cms_link(context, key):
    fallback = _defaults()['links'].get(key, {}).get('value', '#')
    item = _records(context, 'links').get(key)
    value = item.url if item else fallback
    # Keep mailto URLs with their own subject editable while respecting the
    # central association email if the original recipient was not customised.
    original_mailbox = 'mailto:associazione@boristenemilano.com'
    if value.startswith(original_mailbox):
        identity = _records(context, 'identity')
        email = identity.email if identity else 'associazione@boristenemilano.com'
        value = 'mailto:' + email + value[len(original_mailbox):]
    value = value if _safe_link(value) else fallback
    if value.startswith('/'):
        language = get_language()
        # CMS paths are stored in the default language. Resolve them in that
        # language even when the visitor is currently viewing an Italian page.
        with override(settings.LANGUAGE_CODE):
            return translate_url(value, language)
    return value


@register.simple_tag(takes_context=True)
def cms_identity(context, key):
    obj = _records(context, 'identity')
    defaults = {
        'legal_name': 'BORISTENE ETS',
        'beneficiary': 'BORISTENE associazione ETS',
        'tax_code': '97971770157',
        'legal_form': 'Associazione riconosciuta / Ente del Terzo Settore (ETS), non-profit',
        'representative': 'Svetlana Terechtchenko, President',
        'registered_address': 'Via Ugo Tarchetti 1, 20121 Milano (MI), Italy',
        'short_address': 'Via Ugo Tarchetti 1, 20121 Milano, Italy',
        'email': 'associazione@boristenemilano.com',
        'phone': '+39 331 272 0262',
        'iban': 'IT58B0503401727000000003792',
        'swift': 'BAPPIT21633',
        'bank_name': 'Banco BPM · Milan, Italy',
    }
    if key == 'iban_display':
        value = obj.iban if obj else defaults['iban']
        # Group like the association's published account number, preserve past spacing.
        if len(value) == 27 and value.startswith('IT'):
            return f'{value[:4]} {value[4]} {value[5:10]} {value[10:15]} {value[15:23]} {value[23:]}'
        return value
    if key == 'iban_compact':
        return obj.iban if obj else defaults['iban']
    if key == 'email_href':
        return 'mailto:' + (obj.email if obj else defaults['email'])
    if key == 'phone_href':
        return 'tel:' + ''.join(c for c in (obj.phone if obj else defaults['phone']) if c.isdigit() or c == '+')
    if key not in defaults:
        return ''
    if obj:
        return obj.translated(key)
    original = defaults[key]
    return italian_catalog().get(original, original) if get_language() == 'it' else original


@register.simple_tag(takes_context=True)
def language_url(context, language):
    from landing.seo import absolute_public_url, canonical_path
    return absolute_public_url(canonical_path(context['request'], language, context.get('media_page')))


@register.simple_tag
def ui_messages():
    return client_messages()


@register.simple_tag(takes_context=True)
def translated_path(context, language):
    return translate_url(context['request'].get_full_path(), language)
