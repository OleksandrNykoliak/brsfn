from types import SimpleNamespace
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .models import BookClubMeeting, Event, FestivalEdition, Project
from .seo import STATIC_PAGES


class PublicSitemap(Sitemap):
    i18n = True
    languages = ('en', 'it')
    alternates = True
    x_default = True

    def get_urls(self, page=1, site=None, protocol=None):
        origin = urlsplit(settings.PUBLIC_SITE_URL)
        return super().get_urls(page=page, site=SimpleNamespace(domain=origin.netloc), protocol=origin.scheme)


class StaticSitemap(PublicSitemap):
    def items(self):
        return STATIC_PAGES

    def location(self, item):
        return reverse(item)


class ProjectSitemap(PublicSitemap):
    def items(self):
        return Project.objects.filter(is_active=True).order_by('pk')


class EventSitemap(PublicSitemap):
    def items(self):
        return Event.objects.all().order_by('pk')

    def location(self, item):
        return reverse('event-detail', kwargs={'pk': item.pk})


class EditionSitemap(PublicSitemap):
    def items(self):
        return FestivalEdition.objects.filter(
            project__is_active=True, project__category=Project.ANNUAL,
        ).select_related('project').order_by('pk')


class MeetingSitemap(PublicSitemap):
    def items(self):
        return BookClubMeeting.objects.filter(
            project__is_active=True, project__category=Project.MONTHLY,
        ).select_related('project').order_by('pk')


SITEMAPS = {
    'pages': StaticSitemap, 'projects': ProjectSitemap, 'events': EventSitemap,
    'editions': EditionSitemap, 'meetings': MeetingSitemap,
}
