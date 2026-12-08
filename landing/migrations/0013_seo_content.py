"""Frozen, additive SEO copy and confirmed static Webflow mappings."""
import json
from pathlib import Path

from django.db import migrations


def seed_seo(apps, schema_editor):
    seed = json.loads((Path(__file__).parent / '0013_seo_seed.json').read_text(encoding='utf-8'))
    Text = apps.get_model('landing', 'SiteText')
    Redirect = apps.get_model('landing', 'LegacyRedirect')
    alias = schema_editor.connection.alias
    for key, entry in seed['texts'].items():
        item, created = Text.objects.using(alias).get_or_create(key=key, defaults={
            'page': entry['page'], 'section': entry['section'], 'label': entry['label'],
            'text': entry['value'], 'text_it': entry['value_it'],
        })
        if not created and item.text == entry['value'] and not item.text_it:
            item.text_it = entry['value_it']
            item.save(using=alias, update_fields=['text_it', 'updated_at'])
    for old_path, new_path in seed['redirects'].items():
        Redirect.objects.using(alias).get_or_create(old_path=old_path, defaults={'new_path':new_path, 'is_active':True})


class Migration(migrations.Migration):
    dependencies = [('landing', '0012_legacy_redirect')]
    operations = [migrations.RunPython(seed_seo, reverse_code=migrations.RunPython.noop)]
