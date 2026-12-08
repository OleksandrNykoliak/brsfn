import io
import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

from django.conf import settings
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.utils import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone, translation
from django.utils.html import escape

from .models import (Activity, BookClubMeeting, BookClubMeetingPhoto, Event, EventGalleryImage,
                     FestivalEdition, FestivalEditionPhoto, LegacyRedirect,
                     MediaMention, Project, SiteLink, SiteMedia, SiteText, TeamMember)
from .seo import public_path_exists

DATA = Path(__file__).parent / 'data'
SEED = json.loads((Path(__file__).parent / 'migrations/0013_seo_seed.json').read_text())
MANIFEST = json.loads((DATA / 'legacy_webflow_content.json').read_text())


class StaticLegacyTests(TestCase):
    def tearDown(self):
        translation.deactivate()

    def test_unknown_articles_are_real_404s(self):
        for path in ('/statya/missing-article', '/statya/missing-article/', '/it-privacy-policy', '/education'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn('Location', response)
            self.assertIn('noindex', response['X-Robots-Tag'])

    def test_redirects_are_managed_in_content_studio(self):
        self.assertIn(LegacyRedirect, admin.site._registry)


def static_redirect_test(source, target):
    def test(self):
        for method in ('get', 'head'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(source)
                self.assertEqual(response.status_code, 301)
                self.assertEqual(response['Location'], target)
        final = self.client.get(target)
        self.assertEqual(final.status_code, 200)
        if '#' in target:
            self.assertContains(final, 'id="' + target.split('#')[1] + '"')
    return test


for number, (source, target) in enumerate(SEED['redirects'].items()):
    setattr(StaticLegacyTests, f'test_confirmed_static_{number:02d}_{source.strip("/").replace("-", "_")}', static_redirect_test(source, target))


class LegacyValidationTests(TestCase):
    def tearDown(self):
        translation.deactivate()

    def test_chain_is_flattened_when_saved_and_tracking_fragment_is_preserved(self):
        LegacyRedirect.objects.create(old_path='/old-about', new_path='/about')
        entry = LegacyRedirect.objects.create(old_path='/very-old-about', new_path='/old-about')
        self.assertEqual(entry.new_path, '/about/')
        response = self.client.get('/very-old-about?utm_source=mail')
        self.assertEqual(response['Location'], '/about/?utm_source=mail')
        self.assertEqual(self.client.get(response['Location']).status_code, 200)
        self.assertEqual(self.client.get('/contact?utm_source=mail')['Location'], '/?utm_source=mail#newsletter')

    def test_unsafe_and_missing_destinations_are_rejected(self):
        for target in ('https://example.com/', '//example.com/', '/admin/', '/about/%0d%0aX:bad',
                       '/about/../', '/projects/no-such-project/', '/about\\evil', '/%252f%252fevil', '/old-missing'):
            with self.subTest(target=target), self.assertRaises(ValidationError):
                LegacyRedirect.objects.create(old_path='/legacy-input', new_path=target)

    def test_live_pages_and_service_routes_cannot_be_shadowed(self):
        for source in ('/about/', '/', '/it/', '/robots.txt', '/sitemap.xml', '/admin/login/', '/i18n/setlang/', '/media/file'):
            with self.subTest(source=source), self.assertRaises(ValidationError):
                LegacyRedirect.objects.create(old_path=source, new_path='/projects/')

    def test_inactive_pending_entries_do_not_redirect(self):
        entry = LegacyRedirect.objects.create(old_path='/statya/waiting-for-content', new_path='', is_active=False)
        self.assertEqual(self.client.get(entry.old_path).status_code, 404)
        entry.is_active = True
        with self.assertRaises(ValidationError):
            entry.save()

    def test_old_paths_with_queries_fragments_and_encoded_separators_are_rejected(self):
        for source in ('/old?utm=x', '/old#part', '/%2fadmin', '//example.com/', '/old/../about'):
            with self.subTest(source=source), self.assertRaises(ValidationError):
                LegacyRedirect.objects.create(old_path=source, new_path='/about/')

    def test_runtime_cannot_loop_even_when_database_validation_is_bypassed(self):
        LegacyRedirect.objects.bulk_create([
            LegacyRedirect(old_path='/cycle-a', new_path='/cycle-b'),
            LegacyRedirect(old_path='/cycle-b', new_path='/cycle-a'),
        ])
        self.assertEqual(self.client.get('/cycle-a').status_code, 404)
        LegacyRedirect.objects.filter(old_path='/cycle-b').update(new_path='/about/')
        self.assertEqual(self.client.get('/cycle-a')['Location'], '/about/')

    def test_unpublished_and_deleted_targets_are_not_redirected(self):
        project = Project.objects.create(title='Publication', short_description='A report')
        entry = LegacyRedirect.objects.create(old_path='/old-publication', new_path=project.get_absolute_url())
        project.is_active = False
        project.save()
        self.assertEqual(self.client.get(entry.old_path).status_code, 404)
        with self.assertRaises(ValidationError):
            LegacyRedirect.objects.create(old_path='/another-old-publication', new_path=project.get_absolute_url())

    def test_temporary_database_errors_are_not_disguised_as_404(self):
        with patch('landing.models.LegacyRedirect.objects.filter') as query:
            query.return_value.first.side_effect = OperationalError('database is locked')
            with self.assertRaises(OperationalError):
                self.client.get('/about-us')

    def test_site_still_renders_before_the_additive_redirect_table_exists(self):
        with patch('landing.models.LegacyRedirect.objects.filter') as query:
            query.return_value.first.side_effect = OperationalError('no such table: landing_legacyredirect')
            self.assertEqual(self.client.get('/about/').status_code, 200)


@override_settings(PUBLIC_SITE_URL='https://www.boristene.com', SEO_INDEXING_ENABLED=True)
class SEOInfrastructureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.annual = Project.objects.create(title='Annual', category=Project.ANNUAL, short_description='Festival')
        cls.monthly = Project.objects.create(title='Books', category=Project.MONTHLY, short_description='Books')
        cls.inactive = Project.objects.create(title='Hidden', category=Project.ANNUAL, short_description='Hidden', is_active=False)
        cls.event = Event.objects.create(title='A public event', description='Unique event report.', date=date(2025, 1, 1))
        cls.edition = FestivalEdition.objects.create(project=cls.annual, year=2025, title='Annual edition', description='Edition report')
        cls.meeting = BookClubMeeting.objects.create(project=cls.monthly, date=date(2025, 1, 1), title='A meeting', report='Meeting report')
        FestivalEdition.objects.create(project=cls.inactive, year=2024)
        FestivalEdition.objects.create(project=cls.monthly, year=2024)
        BookClubMeeting.objects.create(project=cls.annual, date=date(2025, 1, 1), title='Wrong category')

    def tearDown(self):
        translation.deactivate()

    def test_sitemap_contains_only_reachable_public_pages_in_both_languages(self):
        response = self.client.get('/sitemap.xml', HTTP_HOST='staging.invalid')
        self.assertEqual(response.status_code, 200)
        tree = ElementTree.fromstring(response.content)
        ns = {'s':'http://www.sitemaps.org/schemas/sitemap/0.9', 'x':'http://www.w3.org/1999/xhtml'}
        locations = [node.text for node in tree.findall('s:url/s:loc', ns)]
        self.assertEqual(len(locations), len(set(locations)))
        self.assertEqual(len(locations), 24)  # 7 static + 2 projects + 3 detail pages, in EN/IT.
        for entry in tree.findall('s:url', ns):
            location = entry.find('s:loc', ns).text
            self.assertTrue(location.startswith('https://www.boristene.com/'))
            self.assertEqual(self.client.get(urlsplit(location).path).status_code, 200)
            alternates = {node.attrib['hreflang']:node.attrib['href'] for node in entry.findall('x:link', ns)}
            self.assertEqual(set(alternates), {'en','it','x-default'})
            self.assertEqual(alternates['en'], alternates['x-default'])
        self.assertFalse(any('/admin/' in url or '/statya/' in url or '/hidden/' in url or '/editions/2024/' in url for url in locations))

    def test_canonical_is_stable_and_alternates_are_reciprocal(self):
        for prefix in ('', '/it'):
            for path in ('/', '/projects/', '/archive/', '/privacy-policy/', f'/events/{self.event.pk}/'):
                response = self.client.get(prefix + path + '?utm_source=old', HTTP_HOST='untrusted.invalid')
                expected = 'https://www.boristene.com' + prefix + path
                self.assertContains(response, f'<link rel="canonical" href="{expected}">')
                self.assertContains(response, f'<link rel="alternate" hreflang="en" href="https://www.boristene.com{path}">')
                self.assertContains(response, f'<link rel="alternate" hreflang="it" href="https://www.boristene.com/it{path}">')
                self.assertNotContains(response, 'href="http://untrusted.invalid')
                self.assertNotContains(response, '<meta property="og:title" content="">')

    def test_media_pagination_keeps_its_own_canonical_without_tracking(self):
        for number in range(13):
            MediaMention.objects.create(outlet='News', headline=f'Headline {number}')
        response = self.client.get('/it/?media_page=2&utm_source=test')
        self.assertContains(response, '<link rel="canonical" href="https://www.boristene.com/it/?media_page=2">')
        self.assertContains(response, 'hreflang="en" href="https://www.boristene.com/?media_page=2"')

    def test_robots_and_staging_noindex(self):
        response = self.client.get('/robots.txt')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Type'].startswith('text/plain'))
        self.assertContains(response, 'Sitemap: https://www.boristene.com/sitemap.xml')
        self.assertContains(response, 'Disallow: /admin/')
        self.assertNotContains(response, 'Disallow: /statya/')
        with override_settings(SEO_INDEXING_ENABLED=False):
            self.assertContains(self.client.get('/robots.txt'), 'Disallow: /\n')
            self.assertEqual(self.client.get('/')['X-Robots-Tag'], 'noindex, nofollow')

    def test_archive_has_past_content_and_excludes_future_events(self):
        Event.objects.create(title='Not yet held', date=timezone.localdate() + timedelta(days=1))
        page = self.client.get('/archive/')
        self.assertContains(page, self.event.title)
        self.assertContains(page, self.edition.title)
        self.assertContains(page, self.meeting.title)
        self.assertNotContains(page, 'Not yet held')
        self.assertContains(self.client.get('/it/privacy-policy/'), 'Informativa sulla privacy')


class LegacyContentImportTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = TemporaryDirectory(prefix='brsfn-seo-test-')
        cls.addClassCleanup(cls.directory.cleanup)
        cls.settings_override = override_settings(MEDIA_ROOT=cls.directory.name)
        cls.settings_override.enable()
        cls.addClassCleanup(cls.settings_override.disable)
        from PIL import Image
        buffer = io.BytesIO()
        Image.new('RGB', (4, 4)).save(buffer, format='PNG')
        images = [image for article in MANIFEST['articles'] for image in article['images']]
        images += [entry['image'] for entry in MANIFEST.get('team', []) + MANIFEST.get('archive_photos', [])]
        images += [image for entry in MANIFEST.get('archive_photos', []) for image in entry.get('gallery_images', [])]
        images += MANIFEST.get('other_images', [])
        for image in images:
            target = Path(cls.directory.name) / image['local_path']
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(buffer.getvalue())
        for clip in MANIFEST.get('native_videos', []):
            for field in ('mp4','webm'):
                target = Path(cls.directory.name) / clip[field]['local_path']
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'Unit test media reference fixture')
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        for slug, category in (
            ('book-club-boristene', Project.MONTHLY), ('ukraine-is-ukraine-festival', Project.ANNUAL),
            ('souls-of-mariupol', Project.COLLABORATION), ('unbreakable-ukraine', Project.FLAGSHIP),
            ('ukrainian-cultural-diplomacy-in-italy', Project.COLLABORATION),
        ):
            Project.objects.create(slug=slug, title=slug, category=category, short_description='Existing parent project')
        call_command('import_legacy_content', stdout=io.StringIO())

    def tearDown(self):
        translation.deactivate()

    def test_every_article_has_a_distinct_published_destination(self):
        entries = list(LegacyRedirect.objects.filter(old_path__startswith='/statya/').exclude(old_path__endswith='/'))
        self.assertEqual(len(entries), len(MANIFEST['articles']))
        self.assertEqual(len({entry.new_path for entry in entries}), len(entries))
        for entry in entries:
            self.assertTrue(public_path_exists(entry.new_path))
            self.assertFalse(LegacyRedirect.objects.filter(old_path=urlsplit(entry.new_path).path, is_active=True).exists())

    def test_import_is_idempotent_and_preserves_editorial_changes(self):
        models = [Event, FestivalEdition, BookClubMeeting, LegacyRedirect, TeamMember, Activity,
                  SiteMedia, SiteText, SiteLink, MediaMention, EventGalleryImage,
                  FestivalEditionPhoto, BookClubMeetingPhoto]
        counts = [model.objects.count() for model in models]
        meeting = BookClubMeeting.objects.first()
        meeting.report_it = 'Testo corretto dal redattore'
        meeting.save()
        call_command('import_legacy_content', stdout=io.StringIO())
        self.assertEqual(counts, [model.objects.count() for model in models])
        meeting.refresh_from_db()
        self.assertEqual(meeting.report_it, 'Testo corretto dal redattore')

    def test_missing_content_rolls_back_instead_of_creating_a_placeholder(self):
        bad = {**MANIFEST['articles'][0], 'old_path':'/statya/no-source', 'body':''}
        path = Path(self.directory.name) / 'invalid.json'
        path.write_text(json.dumps({'articles':[bad]}))
        count = Event.objects.count()
        with self.assertRaises(CommandError):
            call_command('import_legacy_content', manifest=str(path), stdout=io.StringIO())
        self.assertEqual(Event.objects.count(), count)
        self.assertFalse(LegacyRedirect.objects.filter(old_path=bad['old_path']).exists())

    def test_source_photographs_team_and_confirmed_videos_are_preserved(self):
        self.assertEqual(TeamMember.objects.count(), len(MANIFEST['team']))
        self.assertEqual(Activity.objects.filter(activity_type='publication').count(), 19)
        self.assertEqual(MediaMention.objects.filter(is_active=False).count(), 0)
        page = self.client.get('/projects/')
        for item in Activity.objects.filter(link__startswith='https://www.youtube.com/'):
            self.assertContains(page, escape(item.link))
        self.assertNotContains(page, '<iframe')  # External players load only on an explicit click.

    def test_video_without_an_invented_synopsis_is_editable_in_the_cms(self):
        from django.forms import modelform_factory
        video = Activity.objects.filter(activity_type='publication').first()
        Form = modelform_factory(Activity, fields=('title','description','link','activity_type'))
        form = Form(instance=video, data={'title':video.title,'description':'','link':video.link,'activity_type':'publication'})
        self.assertTrue(form.is_valid(), form.errors)

    def test_publication_dates_and_actual_event_dates_are_both_preserved(self):
        for source, published, held in (
            ('/statya/nik-sheva-concert', date(2026,4,22), date(2026,5,11)),
            ('/statya/screening-of-from-ukraine-to-hollywood', date(2026,5,5), date(2026,5,14)),
        ):
            redirect = LegacyRedirect.objects.get(old_path=source)
            event = Event.objects.get(pk=int(redirect.new_path.strip('/').split('/')[-1]))
            self.assertEqual(event.date, held)
            self.assertIn(published.isoformat(), event.date_label)
            self.assertIn(published.isoformat(), event.date_label_it)

    def test_historical_registration_urls_are_retained_without_expired_public_ctas(self):
        from .models import SiteLink
        for article in MANIFEST['articles']:
            for link in article.get('rich_links', []):
                if 'registration' not in link['text'].lower():
                    continue
                mapping = LegacyRedirect.objects.get(old_path=article['old_path'])
                event = Event.objects.get(pk=int(mapping.new_path.strip('/').split('/')[-1]))
                self.assertEqual(SiteLink.objects.get(key=f'legacy.registration.event.{event.pk}').url, link['url'])
                self.assertTrue(event.registration_url)
                self.assertNotContains(self.client.get(mapping.new_path), f'href="{event.registration_url}"')

    def test_dry_run_does_not_change_counts(self):
        counts = [model.objects.count() for model in (Event, LegacyRedirect, SiteText, Activity)]
        call_command('import_legacy_content', dry_run=True, stdout=io.StringIO())
        self.assertEqual(counts, [model.objects.count() for model in (Event, LegacyRedirect, SiteText, Activity)])

    def test_original_2024_festival_programme_and_participant_photos_are_published(self):
        article = next(item for item in MANIFEST['articles'] if item['old_path']=='/statya/ukraine-is-ukraine-festival')
        supplement = article['supplements'][0]
        edition = FestivalEdition.objects.get(year=2024)
        self.assertIn(supplement['body'], edition.description)
        self.assertIn(supplement['body_it'], edition.description_it)
        for image in supplement['images']:
            self.assertTrue(edition.photos.filter(image=image['local_path']).exists())
        url = edition.get_absolute_url()
        self.assertContains(self.client.get(url), '27–31 May 2024')
        self.assertContains(self.client.get('/it' + url), '27–31 maggio 2024')

    def test_native_festival_film_and_archive_lightbox_photos_are_preserved(self):
        clip = MANIFEST['native_videos'][0]
        edition = FestivalEdition.objects.get(year=2024)
        page = self.client.get(edition.get_absolute_url())
        self.assertContains(page, '<video class="legacy-native-video"')
        for field in ('mp4','webm','poster'):
            self.assertContains(page, settings.MEDIA_URL + clip[field]['local_path'])
        self.assertNotContains(page, '<p>https://www.boristene.com/media/legacy/')
        for entry in MANIFEST['archive_photos']:
            event = Event.objects.get(title=entry['title'], date=date.fromisoformat(entry['date']))
            self.assertIn('Archive date:', event.date_label)
            self.assertIn(entry['date'], event.date_label_it)
            for image in entry.get('gallery_images', []):
                self.assertTrue(event.gallery_images.filter(image=image['local_path']).exists())
        Activity.objects.filter(link__endswith=settings.MEDIA_URL + clip['mp4']['local_path']).delete()
        self.assertNotContains(self.client.get(edition.get_absolute_url()), 'class="legacy-native-video"')

    def test_existing_webflow_project_photo_uses_the_identical_local_copy(self):
        article = next(item for item in MANIFEST['articles'] if item['old_path'].endswith('book-club-with-marta-serafini'))
        photo = article['images'][0]
        project = Project.objects.get(slug='book-club-boristene')
        project.image_url = photo['source_url']
        project.save()
        call_command('import_legacy_content', stdout=io.StringIO())
        project.refresh_from_db()
        self.assertEqual(project.image.name, photo['local_path'])
        self.assertEqual(project.image_url, photo['source_url'])
        project.image = 'editorial/custom-cover.jpg'
        project.save()
        call_command('import_legacy_content', stdout=io.StringIO())
        project.refresh_from_db()
        self.assertEqual(project.image.name, 'editorial/custom-cover.jpg')


def article_redirect_test(article):
    def test(self):
        for source in (article['old_path'], article['old_path'] + '/'):
            response = self.client.get(source, follow=True)
            self.assertEqual(len(response.redirect_chain), 1)
            self.assertEqual(response.redirect_chain[0][1], 301)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, escape(article['title']))
            self.assertContains(response, escape(article['body'].split('\n\n')[0]))
            for image in article['images']:
                self.assertContains(response, '/media/' + image['local_path'])
            for video in article.get('videos', []):
                self.assertContains(response, escape(video))
            italian = self.client.get('/it' + urlsplit(response.redirect_chain[0][0]).path)
            self.assertEqual(italian.status_code, 200)
            self.assertContains(italian, '<html lang="it">')
            self.assertContains(italian, escape(article['title_it']))
            self.assertContains(italian, escape(article['body_it'].split('\n\n')[0]))
    return test


for article in MANIFEST['articles']:
    setattr(LegacyContentImportTests, 'test_article_' + article['old_path'].rsplit('/',1)[1].replace('-','_'), article_redirect_test(article))
