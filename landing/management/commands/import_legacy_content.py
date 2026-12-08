"""Offline, transactional import of verified Webflow content and local assets."""
import json
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse, resolve
from django.utils.translation import override

from landing.models import (
    Activity, BookClubMeeting, BookClubMeetingPhoto, Event, EventGalleryImage,
    FestivalEdition, FestivalEditionPhoto, LegacyRedirect, MediaMention, Project,
    SiteLink, SiteMedia, SiteText, TeamMember,
)
from landing.seo import public_path_exists


class Command(BaseCommand):
    help = 'Import verified legacy texts, photos, video links and redirects without overwriting editorial changes.'

    def add_arguments(self, parser):
        parser.add_argument('--manifest', default=str(Path(settings.BASE_DIR) / 'landing/data/legacy_webflow_content.json'))
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--allow-missing-media', action='store_true', help='Import available content and explicitly report unavailable image files.')

    def handle(self, *args, **options):
        data = json.loads(Path(options['manifest']).read_text(encoding='utf-8'))
        self.stats = Counter()
        self.allow_missing_media = options['allow_missing_media']
        try:
            with transaction.atomic(), override('en'):
                for article in data['articles']:
                    self.import_article(article)
                for item in data.get('archive_photos', []):
                    self.import_archive_photo(item)
                for member in data.get('team', []):
                    item, created = TeamMember.objects.get_or_create(name=member['name'], defaults={
                        'role': member['role'], 'role_it': member.get('role_it', ''),
                        'bio': member['bio'], 'bio_it': member.get('bio_it', ''),
                        'photo': self.image_path(member['image']),
                    })
                    if item.role == member['role'] and item.bio == member['bio']:
                        self.fill_translations(item, {key:member.get(key, '') for key in ('role_it','bio_it')})
                    self.stats['team_created' if created else 'team_preserved'] += 1
                for number, section in enumerate(data.get('about_sections', []), 1):
                    for field in ('heading', 'body'):
                        item, created = SiteText.objects.get_or_create(
                            key=f'landing.about.history.{number}.{field}', defaults={
                                'page': 'About', 'section': 'Association history',
                                'label': section['heading'][:180], 'text': section[field],
                                'text_it': section.get(field + '_it', ''),
                            },
                        )
                        if item.text == section[field]:
                            self.fill_translations(item, {'text_it':section.get(field + '_it', '')})
                        self.stats['history_texts_created' if created else 'history_texts_preserved'] += 1
                for image in data.get('other_images', []):
                    _, created = SiteMedia.objects.get_or_create(
                        key='legacy.asset.' + Path(image['local_path']).stem, defaults={
                            'page': 'Legacy media', 'section': 'Preserved original assets',
                            'label': (image['caption'] or image['source_page'])[:180],
                            'fallback': image['source_url'], 'image': self.image_path(image),
                        },
                    )
                    self.stats['media_records_created' if created else 'media_records_preserved'] += 1
                assets = {image['source_url']:image for article in data['articles'] for image in article['images']}
                for project in Project.objects.filter(image_url__in=assets):
                    if not project.image:
                        project.image = self.image_path(assets[project.image_url])
                        project.save(update_fields=['image'])
                        self.stats['project_photos_localized'] += 1
                self.import_videos(data)
                for key, entry in data.get('page_copy', {}).items():
                    item, _ = SiteText.objects.get_or_create(key=key, defaults={
                        'page':entry['page'], 'section':entry['section'], 'label':entry['label'],
                        'text':entry['value'], 'text_it':entry['value_it'],
                    })
                    if item.text == entry['value']:
                        self.fill_translations(item, {'text_it':entry['value_it']})
                for key, entry in data.get('page_links', {}).items():
                    SiteLink.objects.get_or_create(key=key, defaults={
                        'page':entry['page'], 'section':entry['section'], 'label':entry['label'], 'url':entry['value'],
                    })
                for page in data.get('source_pages', []):
                    _, created = SiteText.objects.get_or_create(key='legacy.source.' + page['key'], defaults={
                        'page':'Original Webflow copy', 'section':page['path'],
                        'label':('Original ' + page['path'])[:180], 'text':page['text'],
                    })
                    self.stats['source_snapshots_created' if created else 'source_snapshots_preserved'] += 1
                if options['dry_run']:
                    transaction.set_rollback(True)
        except (ValueError, KeyError, Project.DoesNotExist) as error:
            raise CommandError(f'Import rolled back: {error}') from error
        self.stdout.write(json.dumps({'dry_run': options['dry_run'], **self.stats}, sort_keys=True))

    def fill_translations(self, item, values):
        fields = []
        for field, value in values.items():
            if value and not getattr(item, field):
                setattr(item, field, value)
                fields.append(field)
        if fields:
            item.save(update_fields=fields)
            self.stats['translations_filled'] += len(fields)

    def preserve_registration_links(self, item, article):
        if not isinstance(item, Event):
            return
        for link in article.get('rich_links', []):
            if 'registration' not in link['text'].lower():
                continue
            parsed = urlsplit(link['url'])
            if parsed.scheme not in ('http','https') or not parsed.netloc:
                continue
            _, made = SiteLink.objects.get_or_create(key=f'legacy.registration.event.{item.pk}', defaults={
                'page':'Original Webflow links', 'section':'Historical registration',
                'label':article['title'][:180], 'url':link['url'],
            })
            self.stats['registration_links_created'] += int(made)
            if not item.registration_url:
                # Keep the exact original in SiteLink; the existing URLField is
                # 200 characters, so omit tracking on an oversized ticket link.
                value = link['url']
                if len(value) > item._meta.get_field('registration_url').max_length:
                    value = urlunsplit((parsed.scheme,parsed.netloc,parsed.path,'',''))
                if len(value) <= item._meta.get_field('registration_url').max_length:
                    item.registration_url = value
                    item.save(update_fields=['registration_url'])

    @staticmethod
    def article_body(article, field='body', include_supplements=True):
        sections = [article.get(field, '')]
        if include_supplements:
            sections += [entry.get(field, '') for entry in article.get('supplements', [])]
        body = '\n\n'.join(section for section in sections if section)
        if body and article.get('videos'):
            body += '\n\n' + '\n'.join(article['videos'])
        if body and article.get('native_video_files'):
            body += '\n\n' + '\n'.join(settings.PUBLIC_SITE_URL + settings.MEDIA_URL + name for name in article['native_video_files'])
        return body

    @staticmethod
    def article_images(article):
        images = list(article.get('images', []))
        images += [image for entry in article.get('supplements', []) for image in entry.get('images', [])]
        return list({image['local_path']:image for image in images}.values())

    def image_path(self, image):
        if not image:
            return ''
        relative = Path(image['local_path'])
        root = Path(settings.MEDIA_ROOT).resolve()
        target = (root / relative).resolve()
        if relative.is_absolute() or not target.is_relative_to(root):
            raise CommandError('An image path must remain inside MEDIA_ROOT.')
        if not target.is_file():
            if not self.allow_missing_media:
                raise CommandError(f'Missing media: {relative}. Copy the verified legacy media before importing.')
            self.stats['missing_media'] += 1
            self.stderr.write(f'Unavailable media: {image["source_url"]}')
            return ''
        return relative.as_posix()

    def import_article(self, article):
        source = article['old_path']
        existing = LegacyRedirect.objects.filter(old_path=source).first()
        if existing:
            if existing.is_active and not public_path_exists(urlsplit(existing.new_path).path):
                raise CommandError(f'{source} already has an invalid target. Resolve it in Content Studio before retrying.')
            self.stats['articles_preserved'] += 1
            if existing.is_active:
                match = resolve(urlsplit(existing.new_path).path)
                model_field = {
                    'event-detail':(Event,'description'), 'festival-edition':(FestivalEdition,'description'),
                    'book-club-meeting':(BookClubMeeting,'report'),
                }.get(match.view_name)
                if model_field:
                    model, field = model_field
                    lookup = {'pk':match.kwargs['pk']} if 'pk' in match.kwargs else {
                        'project__slug':match.kwargs['slug'], 'year':match.kwargs['year'],
                    }
                    item = model.objects.get(**lookup)
                    original = self.article_body(article, include_supplements=False)
                    complete = self.article_body(article)
                    previous = '\n\n'.join([article['body']] + [part['body'] for part in article.get('supplements',[])])
                    if article.get('videos'):
                        previous += '\n\n' + '\n'.join(article['videos'])
                    if item.title == article['title'] and getattr(item,field).strip() in (original.strip(), complete.strip(), previous.strip()):
                        self.preserve_registration_links(item, article)
                        if getattr(item,field).strip() != complete.strip():
                            setattr(item, field, complete)
                            fields = [field]
                            old_italian = self.article_body(article, 'body_it', include_supplements=False)
                            previous_it = '\n\n'.join([article.get('body_it','')] + [part.get('body_it','') for part in article.get('supplements',[])])
                            if article.get('videos'):
                                previous_it += '\n\n' + '\n'.join(article['videos'])
                            if not getattr(item,field+'_it') or getattr(item,field+'_it').strip() in (old_italian.strip(),previous_it.strip()):
                                setattr(item, field+'_it', self.article_body(article,'body_it'))
                                fields.append(field+'_it')
                            item.save(update_fields=fields)
                            self.stats['source_supplements_added'] += 1
                        self.fill_translations(item, {'title_it':article.get('title_it',''),field+'_it':self.article_body(article,'body_it')})
                        if model is Event and article.get('source_published_date') != article['date']:
                            changed = []
                            if item.date and item.date.isoformat() == article['source_published_date']:
                                item.date = date.fromisoformat(article['date'])
                                changed.append('date')
                                self.stats['event_dates_verified'] += 1
                            if item.date and item.date.isoformat() == article['date']:
                                if not item.date_label:
                                    item.date_label = 'Published: ' + article['source_published_date']
                                    changed.append('date_label')
                                if not item.date_label_it:
                                    item.date_label_it = 'Pubblicato: ' + article['source_published_date']
                                    changed.append('date_label_it')
                            if changed:
                                item.save(update_fields=changed)
                        relation = getattr(item, 'gallery_images', None) or getattr(item, 'photos', None)
                        if relation is not None:
                            for image in self.article_images(article)[1:]:
                                path = self.image_path(image)
                                if not path:
                                    continue
                                photo, created = relation.get_or_create(image=path, defaults={
                                    'caption':image['caption'][:180], 'caption_it':image.get('caption_it','')[:180],
                                })
                                self.stats['gallery_photos_added'] += int(created)
                                if photo.caption == image['caption'][:180]:
                                    self.fill_translations(photo, {'caption_it':image.get('caption_it','')[:180]})
            return
        if article.get('source_http_status') != 200 or not article['body'].strip():
            raise CommandError(f'No verified content for {source}. No placeholder was created.')
        parent = Project.objects.get(slug=article['project_slug'], is_active=True) if article.get('project_slug') else None
        images = self.article_images(article)
        paths = [self.image_path(image) for image in images]
        body = self.article_body(article)
        body_it = self.article_body(article, 'body_it')
        common = {'title': article['title'], 'title_it': article.get('title_it', '')}
        kind = article['content_type']
        if kind == 'event':
            model, gallery, relation, body_field, image_field = Event, EventGalleryImage, 'event', 'description', 'image'
            identity = {'title': article['title'], 'date': date.fromisoformat(article['date'])}
            values = {**common, 'project': parent, 'is_confirmed': True}
            if article.get('source_published_date') != article['date']:
                values['date_label'] = 'Published: ' + article['source_published_date']
                values['date_label_it'] = 'Pubblicato: ' + article['source_published_date']
        elif kind == 'festival_edition':
            if parent.category != Project.ANNUAL:
                raise CommandError(f'{source} requires an annual parent project.')
            model, gallery, relation, body_field, image_field = FestivalEdition, FestivalEditionPhoto, 'edition', 'description', 'cover'
            identity = {'project': parent, 'year': article['year']}
            values = common
        elif kind == 'book_club_meeting':
            if parent.category != Project.MONTHLY:
                raise CommandError(f'{source} requires a monthly parent project.')
            model, gallery, relation, body_field, image_field = BookClubMeeting, BookClubMeetingPhoto, 'meeting', 'report', 'cover'
            identity = {'project': parent, 'title': article['title'], 'date': date.fromisoformat(article['date'])}
            values = common
        else:
            raise CommandError(f'Unsupported content type: {kind}')
        values.update({body_field: body, body_field + '_it': body_it, image_field: paths[0] if paths else ''})
        item, created = model.objects.get_or_create(**identity, defaults={key:value for key,value in values.items() if key not in identity})
        if not created and getattr(item, body_field).strip() != body.strip():
            raise CommandError(f'A different {kind} already matches {source}. Editorial review is required; existing content was not overwritten.')
        self.preserve_registration_links(item, article)
        if created:
            for image, path in zip(images[1:], paths[1:]):
                if path:
                    gallery.objects.create(**{relation: item, 'image': path, 'caption': image['caption'][:180],
                                              'caption_it': image.get('caption_it', '')[:180]})
        target = reverse('event-detail', kwargs={'pk': item.pk}) if kind == 'event' else item.get_absolute_url()
        for old_path in (source, source + '/'):
            _, made = LegacyRedirect.objects.get_or_create(old_path=old_path, defaults={'new_path': target})
            self.stats['redirects_created'] += int(made)
        self.stats[kind + ('s_created' if created else 's_reused')] += 1

    def import_archive_photo(self, entry):
        item, created = Event.objects.get_or_create(title=entry['title'], date=date.fromisoformat(entry['date']), defaults={
            'description': entry.get('body', ''), 'title_it': entry.get('title_it', ''),
            'description_it': entry.get('body_it', ''), 'is_confirmed': True,
            'image': self.image_path(entry['image']),
        })
        self.fill_translations(item, {'title_it':entry.get('title_it',''), 'description_it':entry.get('body_it','')})
        # Preserve the archive's date without silently asserting that it is a
        # verified event date when it disagrees with a separate source report.
        if not item.date_label:
            item.date_label = 'Archive date: ' + entry['date']
            item.date_label_it = 'Data nell’archivio: ' + entry['date']
            item.save(update_fields=['date_label','date_label_it'])
        for image in entry.get('gallery_images', []):
            path = self.image_path(image)
            if path:
                _, made = EventGalleryImage.objects.get_or_create(event=item, image=path, defaults={
                    'caption':image['caption'][:180], 'caption_it':entry.get('title_it','')[:180],
                })
                self.stats['archive_gallery_photos_added'] += int(made)
        self.stats['archive_events_created' if created else 'archive_events_preserved'] += 1

    def import_videos(self, data):
        for clip in data.get('native_videos', []):
            mp4 = self.image_path(clip['mp4'])
            webm = self.image_path(clip['webm'])
            poster = self.image_path(clip['poster'])
            if not mp4:
                continue
            link = settings.PUBLIC_SITE_URL + settings.MEDIA_URL + mp4
            item = Activity.objects.filter(link__endswith=settings.MEDIA_URL + mp4).first()
            if item is None:
                Activity.objects.create(title=clip['title'], title_it=clip['title_it'], description='',
                                        activity_type='publication', link=link, image=poster)
                self.stats['native_videos_created'] += 1
            else:
                self.stats['native_videos_preserved'] += 1
            if webm:
                SiteLink.objects.get_or_create(key='legacy.video.webm.' + Path(mp4).stem, defaults={
                    'page':'Videos', 'section':'Video formats', 'label':clip['title'] + ' — WebM',
                    'url':settings.PUBLIC_SITE_URL + settings.MEDIA_URL + webm,
                })
        candidates = {}
        for article in data['articles']:
            for url in article.get('videos', []):
                candidates[url] = {'title':article['title'], 'title_it':article.get('title_it',''),
                                   'is_confirmed':True, 'date':article['date']}
        for item in data.get('video_catalog', []):
            candidates.setdefault(item['url'], item)
        for url, item in candidates.items():
            if item['is_confirmed']:
                record, created = Activity.objects.get_or_create(link=url, defaults={
                    'title':item['title'][:180], 'title_it':item.get('title_it','')[:180],
                    'description':'', 'activity_type':'publication',
                    'date':date.fromisoformat(item['date']) if item.get('date') else None,
                })
                if record.title == item['title']:
                    self.fill_translations(record, {'title_it':item.get('title_it','')[:180]})
                if item.get('source_title'):
                    # Remove only the exact inactive quarantine records created
                    # by this importer once their real video identity is verified.
                    reconciled, _ = MediaMention.objects.filter(
                        article_url=url, outlet='BORISTENE legacy video — unverified',
                        headline=item['source_title'], is_active=False,
                    ).delete()
                    self.stats['demo_labels_reconciled'] += reconciled
                self.stats['videos_created' if created else 'videos_preserved'] += 1
            else:
                _, created = MediaMention.objects.get_or_create(article_url=url, defaults={
                    'outlet':'BORISTENE legacy video — unverified', 'headline':item['source_title'],
                    'media_type':MediaMention.VIDEO, 'is_active':False,
                    'excerpt':'Unverified CMS demo label on the old video page. Review the original video before publishing.',
                })
                self.stats['unverified_videos_saved' if created else 'unverified_videos_preserved'] += 1
