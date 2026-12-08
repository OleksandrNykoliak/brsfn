from django.shortcuts import get_object_or_404, redirect, render
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.contrib import messages
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django.conf import settings
from django.http import HttpResponse
from datetime import date

from .forms import ContactRequestForm

from .models import (FAQ, Activity, Event, MediaMention, Partner,
                     Project, TeamMember, FestivalEdition, BookClubMeeting, ProjectSupporter)
from .models import ContactRequest, SupportTier, SiteText


@require_http_methods(['GET', 'HEAD', 'POST'])
def homeview(request):
    if request.method == 'POST':
        contact_form = ContactRequestForm(request.POST)
        if contact_form.is_valid():
            contact_form.save()
            messages.success(
                request, _('Thank you. We have received your details and will be in touch.'),
                extra_tags='contact-request',
            )
            return redirect(reverse('homeview') + '#newsletter')
    else:
        interest = request.GET.get('interest', ContactRequest.Interest.UPDATES)
        if interest not in ContactRequest.Interest.values:
            interest = ContactRequest.Interest.UPDATES
        contact_form = ContactRequestForm(initial={'interest': interest})

    media_page = Paginator(
        MediaMention.objects.filter(is_active=True).order_by('display_order', '-published_at', '-created_at', '-pk'),
        12,
    ).get_page(request.GET.get('media_page'))
    context = {
        'contact_form': contact_form,
        'projects': Project.ordered_for_display(),
        'media_mentions': media_page,
        'media_page': media_page,
        'media_page_range': media_page.paginator.get_elided_page_range(media_page.number, on_each_side=1, on_ends=1),
        'partners': Partner.objects.all(),
        'credited_partners': Partner.objects.filter(credits__isnull=False).distinct().prefetch_related('credits__project', 'credits__event'),
        'other_partners': Partner.objects.filter(credits__isnull=True),
        'project_supporters': ProjectSupporter.objects.filter(project__is_active=True).select_related('project'),
        'support_levels': SupportTier.objects.filter(is_active=True),
        'team_members': TeamMember.objects.all(),
        'faqs': FAQ.objects.all(),
        'activities': Activity.objects.all().order_by('-date', '-id')[:6],
    }
    return render(request, 'homepage.html', context, status=400 if contact_form.errors else 200)

def projects_list(request):
    return render(request, 'landing/projects.html', {
        'projects': Project.ordered_for_display(),
        'channel_videos': Activity.objects.filter(activity_type='publication').filter(
            Q(link__startswith='https://www.youtube.com/') | Q(link__startswith='https://youtu.be/'),
        ),
        'upcoming_events': Event.objects.filter(
            Q(date__gte=timezone.localdate()) | Q(date__isnull=True),
        ).prefetch_related('gallery_images').order_by(F('date').asc(nulls_last=True), 'display_order', 'pk'),
    })

def project_detail(request, slug):
    project = get_object_or_404(
        Project.objects.prefetch_related('gallery_images', 'events__gallery_images', 'supporters', 'festival_editions__photos', 'book_club_meetings__photos', 'partner_credits__partner'),
        slug=slug,
        is_active=True,
    )
    return render(request, 'landing/project_detail.html', {
        'project': project,
    })

def about_page(request):
    records = {entry.key: entry for entry in SiteText.objects.filter(key__startswith='landing.about.history.')}
    history = []
    for number in range(1, 5):
        heading = records.get(f'landing.about.history.{number}.heading')
        body = records.get(f'landing.about.history.{number}.body')
        if heading and body:
            history.append({'heading': heading, 'body': body})
    return render(request, 'landing/about.html', {'team_members': TeamMember.objects.all(), 'about_history': history})

def join_page(request):
    return render(request, 'landing/join.html', {'partners': Partner.objects.all()})
def support_page(request):
    return render(request, 'landing/support.html', {'support_levels': SupportTier.objects.filter(is_active=True)})


def event_detail(request, pk):
    event = get_object_or_404(Event.objects.select_related('project').prefetch_related('gallery_images', 'partner_credits__partner'), pk=pk)
    return render(request, 'landing/event_detail.html', {'event': event})


def festival_edition_detail(request, slug, year):
    project = get_object_or_404(Project, slug=slug, category=Project.ANNUAL, is_active=True)
    edition = get_object_or_404(FestivalEdition.objects.prefetch_related('photos'), project=project, year=year)
    return render(request, 'landing/festival_edition.html', {'project': project, 'edition': edition})


def book_club_meeting_detail(request, slug, pk):
    project = get_object_or_404(Project, slug=slug, category=Project.MONTHLY, is_active=True)
    meeting = get_object_or_404(BookClubMeeting.objects.prefetch_related('photos'), project=project, pk=pk)
    return render(request, 'landing/book_club_meeting.html', {'project': project, 'meeting': meeting})


def archive_page(request):
    today = timezone.localdate()
    entries = []
    for event in Event.objects.filter(date__lte=today).order_by('-date', '-pk'):
        entries.append({'date': event.date, 'title': event.localized.title,
                        'url': reverse('event-detail', kwargs={'pk': event.pk}),
                        'image': event.image, 'text': event.localized.description})
    for meeting in BookClubMeeting.objects.filter(
        date__lte=today, project__is_active=True, project__category=Project.MONTHLY,
    ).select_related('project'):
        entries.append({'date': meeting.date, 'title': meeting.localized.title,
                        'url': meeting.get_absolute_url(), 'image': meeting.cover,
                        'text': meeting.localized.report})
    for edition in FestivalEdition.objects.filter(
        year__lte=today.year, project__is_active=True, project__category=Project.ANNUAL,
    ).select_related('project'):
        entries.append({'date': date(edition.year, 1, 1), 'year_only': True,
                        'title': edition.localized.title or edition.project.localized.title,
                        'url': edition.get_absolute_url(), 'image': edition.cover,
                        'text': edition.localized.description})
    for project in Project.objects.filter(is_active=True, status=Project.PAST):
        entries.append({'date': date(project.year or project.created_at.year, 1, 1), 'year_only': True,
                        'title': project.localized.title, 'url': project.get_absolute_url(),
                        'image': project.image, 'image_url': project.image_url,
                        'text': project.localized.short_description})
    entries.sort(key=lambda entry: entry['date'], reverse=True)
    return render(request, 'landing/archive.html', {'archive_entries': entries})


def privacy_policy(request):
    return render(request, 'landing/privacy_policy.html')


@require_http_methods(['GET', 'HEAD'])
def robots_txt(request):
    rules = ['User-agent: *']
    if settings.SEO_INDEXING_ENABLED:
        rules += ['Allow: /', 'Disallow: /admin/', 'Disallow: /i18n/']
    else:
        rules += ['Disallow: /']
    rules += ['', 'Sitemap: ' + settings.PUBLIC_SITE_URL + '/sitemap.xml', '']
    return HttpResponse('\n'.join(rules), content_type='text/plain; charset=utf-8')
