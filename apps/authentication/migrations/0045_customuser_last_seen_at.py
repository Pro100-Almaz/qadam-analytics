from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('authentication', '0044_soft_delete')]
    operations = [
        migrations.AddField(
            model_name='customuser',
            name='last_seen_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
