from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.utils import OperationalError, ProgrammingError
from django.http import HttpResponsePermanentRedirect

from .seo import final_redirect_target, public_path_exists, with_tracking_query


class LegacyRedirectMiddleware:
    """Runs before Locale/CommonMiddleware, including slashless Webflow paths."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in ('GET', 'HEAD'):
            from .models import LegacyRedirect
            try:
                entry = LegacyRedirect.objects.filter(old_path=request.path_info, is_active=True).first()
                if entry and not public_path_exists(request.path_info):
                    redirects = dict(LegacyRedirect.objects.filter(is_active=True).values_list('old_path', 'new_path'))
                    target = final_redirect_target(entry.new_path, source_path=entry.old_path, redirect_map=redirects)
                    return HttpResponsePermanentRedirect(with_tracking_query(target, request.META.get('QUERY_STRING', '')))
            except (OperationalError, ProgrammingError) as error:
                # Only tolerate the additive table before migration. A temporary
                # database outage must not misreport moved content as deleted.
                message = str(error).lower()
                if 'landing_legacyredirect' not in message or not any(
                    text in message for text in ('no such table', 'does not exist')
                ):
                    raise
            except ValidationError:
                # Deleted/unpublished destinations remain real 404s rather than
                # being redirected to an unrelated placeholder.
                pass
        return self.get_response(request)


class SearchIndexingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (not settings.SEO_INDEXING_ENABLED or response.status_code >= 400 or
                request.path_info.startswith(('/admin/', '/i18n/'))):
            response['X-Robots-Tag'] = 'noindex, nofollow'
        return response
