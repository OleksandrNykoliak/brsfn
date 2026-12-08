"""Public projects, localized actions and content migration regressions."""
import importlib
from datetime import timedelta
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import TestCase
from django.utils import timezone, translation

from .models import Event, FestivalEdition, Partner, PartnerCredit, Project, SiteLink, SiteText


class ProjectPageUpdatesTests(TestCase):
    def setUp(self):
        translation.activate('en')
        self.project_url = self.project.get_absolute_url()

    def tearDown(self):
        translation.deactivate()

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(
            title='Cinque anni', short_description='A cultural project',
            category=Project.ANNUAL, registration_url='https://example.com/support',
            website_text='Support the project', website_text_it='Sostieni il progetto',
        )

    def test_upcoming_includes_today_future_and_undated_but_excludes_past(self):
        today = timezone.localdate()
        future = Event.objects.create(title='Future gathering', date=today + timedelta(days=10))
        same_day = Event.objects.create(title='Gathering today', date=today)
        undated = Event.objects.create(title='Gathering to be scheduled')
        past = Event.objects.create(title='Old gathering', date=today - timedelta(days=1))
        response = self.client.get('/projects/')
        self.assertEqual(list(response.context['upcoming_events']), [same_day, future, undated])
        for event in (same_day, future, undated):
            self.assertContains(response, f'href="/events/{event.pk}/"')
        self.assertNotContains(response, past.title)

    def test_empty_upcoming_and_localized_youtube_block_use_editable_channel(self):
        SiteLink.objects.filter(key='landing.header.l0003').update(url='https://www.youtube.com/@custom')
        for prefix, heading in [('', 'YouTube channel'), ('/it', 'Canale YouTube')]:
            with self.subTest(prefix=prefix):
                response = self.client.get(prefix + '/projects/')
                self.assertContains(response, heading)
                self.assertContains(response, 'id="upcoming"')
                self.assertContains(response, 'href="https://www.youtube.com/@custom"')
                self.assertNotContains(response, 'class="cal-row')

    def test_collaboration_key_keeps_localized_other_projects_label(self):
        self.project.category = Project.COLLABORATION
        self.project.save()
        for prefix, label in [('', 'Other projects'), ('/it', 'Altri progetti')]:
            self.assertContains(self.client.get(prefix + '/projects/'), label)
            self.assertContains(self.client.get(prefix + self.project_url), label)

    def test_empty_project_sections_are_hidden_and_populated_sections_return(self):
        url = self.project_url
        for prefix in ('', '/it'):
            response = self.client.get(prefix + url)
            for section in ('editions', 'project-events', 'project-supporters', 'related-projects'):
                self.assertNotContains(response, f'id="{section}"')
        FestivalEdition.objects.create(project=self.project, year=2030, description='Festival recap')
        Event.objects.create(project=self.project, title='Related gathering')
        partner = Partner.objects.create(name='Project patron')
        PartnerCredit.objects.create(project=self.project, partner=partner)
        response = self.client.get(url)
        for section in ('editions', 'project-events', 'project-supporters'):
            self.assertContains(response, f'id="{section}"')
        self.assertContains(response, 'Project patron')

    def test_external_link_uses_website_text_in_both_languages(self):
        for prefix, label in [('', 'Support the project'), ('/it', 'Sostieni il progetto')]:
            response = self.client.get(prefix + self.project_url)
            self.assertContains(response, (
                '<a class="editorial-text-link" href="https://example.com/support" '
                f'target="_blank" rel="noopener noreferrer">{label}</a>'
            ), html=True)
            self.assertNotContains(response, 'class="editorial-project-note"')

    def test_blank_external_label_falls_back_and_note_survives_without_url(self):
        self.project.website_text = self.project.website_text_it = ''
        self.project.save()
        self.assertContains(self.client.get(self.project.get_absolute_url()), 'Visit the project website')
        self.project.website_text = 'An editorial note'
        self.project.registration_url = ''
        self.project.save()
        response = self.client.get(self.project.get_absolute_url())
        self.assertContains(response, 'An editorial note')
        self.assertContains(response, 'class="editorial-project-note"')

    def test_support_contacts_reach_localized_form_with_other_interest_selected(self):
        for prefix in ('', '/it'):
            target = prefix + '/?interest=other#newsletter'
            for path in ('/support/', self.project_url):
                response = self.client.get(prefix + path)
                self.assertContains(response, f'href="{target}"')
            form_page = self.client.get(prefix + '/?interest=other')
            self.assertContains(form_page, 'id="newsletter"')
            self.assertEqual(form_page.context['contact_form'].initial['interest'], 'other')

    def test_migration_is_repeatable_and_preserves_custom_cms_values(self):
        migration = importlib.import_module('landing.migrations.0011_projects_page_updates')
        SiteLink.objects.filter(key='landing.support.l0001').update(url='https://example.com/contact')
        SiteText.objects.filter(key='landing.projects.t0035').update(text_it='Video personalizzati')
        SiteText.objects.filter(key='landing.projects.t0026').update(text='Custom category', text_it='Categoria personalizzata')
        SiteLink.objects.filter(key='landing.project-detail.l0001').update(url=migration.CONTACT_LINKS['landing.project-detail.l0001'][1])
        schema_editor = SimpleNamespace(connection=connection)
        migration.update_project_content(apps, schema_editor)
        migration.update_project_content(apps, schema_editor)
        self.assertEqual(SiteLink.objects.get(key='landing.support.l0001').url, 'https://example.com/contact')
        self.assertEqual(SiteText.objects.get(key='landing.projects.t0035').text_it, 'Video personalizzati')
        category = SiteText.objects.get(key='landing.projects.t0026')
        self.assertEqual((category.text, category.text_it), ('Custom category', 'Categoria personalizzata'))
        self.assertEqual(SiteLink.objects.get(key='landing.project-detail.l0001').url, '/?interest=other#newsletter')
