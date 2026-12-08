"""Check real HTTP responses, final content, SEO metadata and local media."""
import csv
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from xml.etree import ElementTree

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from landing.models import LegacyRedirect


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.canonical = []
        self.alternates = {}
        self.ids = set()
        self.text = []
        self.metadata = {}
        self.skip = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script','style'):
            self.skip += 1
        if attrs.get('id'):
            self.ids.add(attrs['id'])
        if tag == 'link' and attrs.get('rel') == 'canonical':
            self.canonical.append(attrs.get('href'))
        if tag == 'link' and attrs.get('rel') == 'alternate':
            self.alternates[attrs.get('hreflang')] = attrs.get('href')
        if tag == 'meta':
            self.metadata[attrs.get('property') or attrs.get('name')] = attrs.get('content','')

    def handle_endtag(self, tag):
        if tag in ('script','style') and self.skip:
            self.skip -= 1

    def handle_data(self, value):
        if not self.skip:
            self.text.append(value)

    def contains(self, value):
        return ' '.join(value.split()) in ' '.join(' '.join(self.text).split())


class Command(BaseCommand):
    help = 'Verify the migration against a running local HTTP server and write the requested CSV plus JSON evidence.'

    def add_arguments(self, parser):
        parser.add_argument('--base-url', default='http://127.0.0.1:4456')
        parser.add_argument('--csv', default='SEO_MIGRATION_URLS.csv')
        parser.add_argument('--evidence', default='SEO_MIGRATION_HTTP_CHECKS.json')

    def handle(self, *args, **options):
        root = Path(settings.BASE_DIR) / 'landing/data'
        inventory = json.loads((root/'legacy_webflow_inventory.json').read_text())
        manifest = json.loads((root/'legacy_webflow_content.json').read_text())
        media = json.loads((root/'legacy_media_inventory.json').read_text())
        base = options['base_url'].rstrip('/')
        if urlsplit(base).hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise CommandError('This audit is local-only. Use a loopback HTTP server.')
        opener = build_opener(NoRedirect)
        cache = {}

        def fetch(path, method='GET'):
            key = (method, path)
            if key not in cache:
                parts = urlsplit(path)
                url = base + urlunsplit(('', '', parts.path, parts.query, ''))
                try:
                    response = opener.open(Request(url, method=method), timeout=20)
                except HTTPError as error:
                    response = error
                with response:
                    cache[key] = (response.code, dict(response.headers), response.read().decode('utf-8', errors='replace'))
            return cache[key]

        redirects = dict(LegacyRedirect.objects.filter(is_active=True).values_list('old_path','new_path'))
        sources = {item['path']:item for item in inventory['pages']}
        articles = {item['old_path']:item for item in manifest['articles']}
        rows, failures = [], []
        for path in sorted(set(sources) | set(redirects)):
            source = sources.get(path, sources.get(path.rstrip('/'), {}))
            article = articles.get(path.rstrip('/'))
            target = redirects.get(path, path)
            expected = 301 if path in redirects else (404 if source.get('status') == 404 and path != '/sitemap.xml' else 200)
            actual, headers, body = fetch(path)
            origin_status = str(source.get('status')) if path in sources else 'slash alias not individually fetched'
            notes = [f'Webflow HTTP {origin_status}. Verified on local HTTP server.']
            valid = actual == expected
            if expected == 301:
                valid &= headers.get('Location') == target
                final_status, final_headers, final_body = fetch(target)
                valid &= final_status == 200 and 'Location' not in final_headers
                page = Page(final_body)
                fragment = urlsplit(target).fragment
                valid &= not fragment or fragment in page.ids
                notes.append(f'Final HTTP {final_status}; one hop; target {target}.')
                if article:
                    valid &= page.contains(article['title']) and page.contains(article['body'])
                    for image in article['images']:
                        valid &= '/media/' + image['local_path'] in final_body
                    for video in article.get('videos', []):
                        valid &= video.replace('&','&amp;') in final_body
                    notes.append('Full English source text, title, photograph references and video links checked.')
                    notes.append(article['notes'])
                    italian_target = '/it' + urlsplit(target).path
                    italian_status, _, italian_body = fetch(italian_target)
                    italian_page = Page(italian_body)
                    valid &= italian_status == 200 and italian_page.contains(article['title_it']) and italian_page.contains(article['body_it'])
                    for supplement in article.get('supplements', []):
                        valid &= page.contains(supplement['body']) and italian_page.contains(supplement['body_it'])
                        for image in supplement.get('images', []):
                            valid &= '/media/' + image['local_path'] in final_body
                    for filename in article.get('native_video_files', []):
                        valid &= settings.MEDIA_URL + filename in final_body and settings.MEDIA_URL + filename in italian_body
                    notes.append('Full Italian title and translated report checked over HTTP.')
            if expected == 404:
                status = 'source_unavailable_review'
                notes.append('No unverified redirect or invented content was created.')
            else:
                status = 'verified_local' if valid else 'FAILED'
            if not valid:
                failures.append(path)
            content_type = article['content_type'] if article else (
                'service' if path in ('/robots.txt','/sitemap.xml') else 'static_page'
            )
            rows.append({
                'old_url':settings.PUBLIC_SITE_URL + path,
                'new_url':settings.PUBLIC_SITE_URL + target if expected != 404 else '',
                'content_type':content_type,'expected_http_status':expected,'actual_http_status':actual,
                'migration_status':status,'notes':' '.join(notes),
            })
        sitemap_status, _, sitemap_xml = fetch('/sitemap.xml')
        if sitemap_status != 200:
            raise CommandError('Sitemap did not return HTTP 200.')
        ns = {'s':'http://www.sitemaps.org/schemas/sitemap/0.9', 'x':'http://www.w3.org/1999/xhtml'}
        tree = ElementTree.fromstring(sitemap_xml)
        urls = [node.text for node in tree.findall('s:url/s:loc',ns)]
        for url in urls:
            parts = urlsplit(url)
            status, headers, body = fetch(parts.path)
            page = Page(body)
            checks = (status == 200 and 'Location' not in headers and page.canonical == [url]
                      and set(page.alternates) == {'en','it','x-default'}
                      and page.metadata.get('description') and page.metadata.get('og:title')
                      and page.metadata.get('og:url') == url)
            if not checks:
                failures.append('sitemap target/metadata: ' + url)
            for alternate in page.alternates.values():
                if not alternate.startswith(settings.PUBLIC_SITE_URL + '/'):
                    failures.append('alternate origin: ' + alternate)
        for image in media['assets']:
            if image['status'] == 'downloaded':
                status, _, _ = fetch(settings.MEDIA_URL + image['local_path'], method='HEAD')
                if status != 200:
                    failures.append('media: ' + image['local_path'])
        rows_path = Path(options['csv'])
        with rows_path.open('w', encoding='utf-8', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=[
                'old_url','new_url','content_type','expected_http_status','actual_http_status','migration_status','notes',
            ])
            writer.writeheader()
            writer.writerows(rows)
        evidence = {
            'checked_at':datetime.now(timezone.utc).isoformat(),
            'verification_scope':'Local running Django HTTP server; the production Webflow origin is unchanged.',
            'local_origin':base,'public_origin':settings.PUBLIC_SITE_URL,
            'legacy_inventory_urls':len(sources),'csv_rows':len(rows),'active_redirects':len(redirects),
            'sitemap_urls':len(urls),'downloaded_images':sum(item['status']=='downloaded' and item.get('kind','image')=='image' for item in media['assets']),
            'downloaded_native_video_files':sum(item['status']=='downloaded' and item.get('kind')=='video' for item in media['assets']),
            'confirmed_youtube_urls':len({url for article in manifest['articles'] for url in article.get('videos',[])} |
                                       {item['url'] for item in manifest.get('video_catalog',[]) if item['is_confirmed']}),
            'native_video_clips':len(manifest.get('native_videos',[])),
            'http_requests':len(cache),'failed_checks':failures,
            'verified_legacy_rows':sum(row['migration_status']=='verified_local' for row in rows),
            'source_unavailable_urls':[row['old_url'] for row in rows if row['migration_status']=='source_unavailable_review'],
            'responses':[{'method':key[0],'path':key[1],'http_status':value[0],
                          'location':value[1].get('Location')} for key,value in cache.items()],
        }
        Path(options['evidence']).write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n', encoding='utf-8')
        self.stdout.write(json.dumps({key:value for key,value in evidence.items() if key!='responses'},ensure_ascii=False))
        if failures:
            raise CommandError(f'{len(failures)} checks failed; see {options["evidence"]}.')
