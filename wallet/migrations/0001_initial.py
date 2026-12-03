from decimal import Decimal
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ('orders', '0003_move_coupons_to_promotions'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name='Wallet',
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('balance', models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12)),
                        ('is_active', models.BooleanField(default=True)),
                        ('created_at', models.DateTimeField(auto_now_add=True)),
                        ('updated_at', models.DateTimeField(auto_now=True)),
                        ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='wallet', to=settings.AUTH_USER_MODEL)),
                    ],
                    options={
                        'verbose_name': 'Wallet',
                        'verbose_name_plural': 'Wallets',
                        'db_table': 'wallets',
                    },
                ),
                migrations.CreateModel(
                    name='WalletTransaction',
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('amount', models.DecimalField(decimal_places=2, max_digits=12)),
                        ('transaction_type', models.CharField(choices=[('CREDIT', 'Credit (+)'), ('DEBIT', 'Debit (-)')], max_length=10)),
                        ('source', models.CharField(choices=[('TOP_UP', 'Wallet Top-Up'), ('ORDER_PAYMENT', 'Order Payment'), ('ORDER_REFUND', 'Order Refund / Return'), ('ADMIN_ADJUSTMENT', 'Admin Adjustment')], max_length=30)),
                        ('description', models.CharField(blank=True, max_length=255, null=True)),
                        ('reference_id', models.CharField(blank=True, db_index=True, max_length=100, null=True)),
                        ('balance_after', models.DecimalField(decimal_places=2, max_digits=12)),
                        ('created_at', models.DateTimeField(auto_now_add=True)),
                        ('wallet', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='transactions', to='wallet.wallet')),
                    ],
                    options={
                        'db_table': 'wallet_transactions',
                        'ordering': ['-created_at'],
                    },
                ),
            ],
            database_operations=[]
        ),
    ]