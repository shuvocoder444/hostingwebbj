from django.db import migrations


def clear_legacy_codes(apps, schema_editor):
    """Invalidate old plaintext OTPs and erase them during the hash rollout."""
    EmailOTP = apps.get_model('accounts', 'EmailOTP')
    EmailOTP.objects.exclude(otp_code__regex=r'^[0-9a-f]{64}$').update(
        otp_code='',
        is_used=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0003_alter_emailotp_otp_code'),
    ]

    operations = [
        migrations.RunPython(clear_legacy_codes, migrations.RunPython.noop),
    ]
