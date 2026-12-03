import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('orders', '0004_move_wallet_to_wallet'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name='ReturnRequest',
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('return_type', models.CharField(choices=[('REFUND', 'Return & Refund to Wallet'), ('REPLACEMENT', 'Replacement Unit')], default='REFUND', max_length=20)),
                        ('reason_type', models.CharField(choices=[('DAMAGED', 'Damaged in transit'), ('DEFECTIVE', 'Defective / Not functioning'), ('WRONG_ITEM', 'Wrong product delivered'), ('SIZE_FIT', 'Size / Fit issue'), ('CHANGED_MIND', 'Changed mind / Not needed'), ('OTHER', 'Other reason')], default='DAMAGED', max_length=30)),
                        ('reason', models.TextField(help_text='Mandatory reason for return request.')),
                        ('status', models.CharField(choices=[('PENDING', 'Pending Review'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected')], db_index=True, default='PENDING', max_length=20)),
                        ('admin_notes', models.TextField(blank=True, null=True)),
                        ('created_at', models.DateTimeField(auto_now_add=True)),
                        ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                        ('order', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='return_request', to='orders.order')),
                        ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='return_requests', to=settings.AUTH_USER_MODEL)),
                    ],
                    options={
                        'db_table': 'order_return_requests',
                        'ordering': ['-created_at'],
                    },
                ),
            ],
            database_operations=[],
        ),
    ]