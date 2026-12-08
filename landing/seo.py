"""Canonical public URLs shared by templates, sitemaps and legacy redirects."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit, unquote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.urls import Resolver404, resolve, reverse
from django.utils.translation import override


STATIC_PAGES = ('homeview', 'projects', 'about', 'join', 'support', 'archive', 'privacy-policy')


def absolute_public_url(path):
    return settings.PUBLIC_SITE_URL.rstrip('/') + path


def canonical_path(request, language, media_page=None):
    match = request.resolver_match
    with override(language):
        path = reverse(match.view_name, args=match.args, kwargs=match.kwargs)
    if match.view_name == 'homeview' and media_page is not None and media_page.number > 1:
        path += '?' + urlencode({'media_page': media_page.number})
    return path


def validate_local_url(value, *, source=False):
    """Forbid external destinations and ambiguous/encoded redirect paths."""
    if not value or not value.startswith('/') or value.startswith('//'):
        raise ValidationError('Use a local path beginning with a single /.')
    try:
        parts = urlsplit(value)
    except ValueError as error:
        raise ValidationError('Invalid URL.') from error
    decoded = unquote(value)
    if (parts.scheme or parts.netloc or '\\' in decoded or
            any(ord(char) < 32 or ord(char) == 127 for char in decoded) or
            '//' in unquote(parts.path) or '%' in unquote(parts.path) or
            any(segment in ('.', '..') for segment in unquote(parts.path).split('/'))):
        raise ValidationError('Use an unambiguous local URL without encoded separators or control characters.')
    if unquote(parts.path) != parts.path:
        raise ValidationError('Store the decoded path, without percent-encoded characters.')
    if source and (parts.query or parts.fragment):
        raise ValidationError('Old paths must not contain a query string or fragment.')
    if source and (parts.path in ('/sitemap.xml', '/robots.txt') or
                   parts.path.startswith(('/admin/', '/i18n/', '/static/', '/media/'))):
        raise ValidationError('Administrative and service paths cannot be legacy redirect sources.')
    return parts


def public_path_exists(path):
    """A matching URL pattern is insufficient: the published record must exist."""
    from .models import BookClubMeeting, Event, FestivalEdition, Project

    language = 'it' if path.startswith('/it/') else 'en'
    with override(language):
        try:
            match = resolve(path)
        except Resolver404:
            return False
    name, values = match.view_name, match.kwargs
    if name in STATIC_PAGES:
        return True
    if name == 'project-detail':
        return Project.objects.filter(slug=values['slug'], is_active=True).exists()
    if name == 'event-detail':
        return Event.objects.filter(pk=values['pk']).exists()
    if name == 'festival-edition':
        return FestivalEdition.objects.filter(
            project__slug=values['slug'], year=values['year'],
            project__is_active=True, project__category=Project.ANNUAL,
        ).exists()
    if name == 'book-club-meeting':
        return BookClubMeeting.objects.filter(
            pk=values['pk'], project__slug=values['slug'],
            project__is_active=True, project__category=Project.MONTHLY,
        ).exists()
    return False


def final_redirect_target(new_path, *, source_path, redirect_map):
    """Flatten even bypassed/old DB chains and fail closed on loops or dead ends."""
    visited = {source_path}
    current = new_path
    for _ in range(len(redirect_map) + 2):
        parts = validate_local_url(current)
        if parts.path in visited:
            raise ValidationError('This redirect would create a loop.')
        visited.add(parts.path)
        next_url = redirect_map.get(parts.path)
        if next_url:
            next_parts = validate_local_url(next_url)
            current = urlunsplit(('', '', next_parts.path, next_parts.query or parts.query,
                                 next_parts.fragment or parts.fragment))
            continue
        if public_path_exists(parts.path):
            return current
        # Bypass CommonMiddleware's trailing-slash hop.
        if not parts.path.endswith('/') and public_path_exists(parts.path + '/'):
            normalized = urlunsplit(('', '', parts.path + '/', parts.query, parts.fragment))
            if parts.path + '/' in visited:
                raise ValidationError('This redirect would create a loop.')
            return normalized
        raise ValidationError('The destination must be an existing published public page.')
    raise ValidationError('The redirect chain is too long.')


def with_tracking_query(destination, query):
    parts = urlsplit(destination)
    target_query = parse_qsl(parts.query, keep_blank_values=True)
    reserved = {key for key, _ in target_query}
    merged = target_query + [(key, value) for key, value in parse_qsl(query, keep_blank_values=True)
                             if key not in reserved]
    return urlunsplit(('', '', parts.path, urlencode(merged), parts.fragment))
