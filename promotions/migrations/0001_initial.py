from decimal import Decimal
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ('orders', '0002_coupon_returnrequest_reason_type_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="Coupon",
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('code', models.CharField(db_index=True, max_length=50, unique=True)),
                        ('discount_type', models.CharField(choices=[('PERCENTAGE', 'Percentage (%)'), ('FLAT', 'Flat Amount (₹)')], default='PERCENTAGE', max_length=20)),
                        ('discount_value', models.DecimalField(decimal_places=2, max_digits=12)),
                        ('min_order_amount', models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12)),
                        ('max_discount_amount', models.DecimalField(blank=True, decimal_places=2, help_text='Maximum discount cap for percentage discounts.', max_digits=12, null=True)),
                        ('start_date', models.DateTimeField(default=django.utils.timezone.now)),
                        ('end_date', models.DateTimeField()),
                        ('usage_limit', models.PositiveIntegerField(default=100, help_text='Total times this coupon can be redeemed across all customers')),
                        ('per_usage_limit', models.PositiveIntegerField(default=1, help_text='Maximum times a single customer can redeem this coupon.')),
                        ('times_used', models.PositiveIntegerField(default=0)),
                        ('is_active', models.BooleanField(db_index=True, default=True)),
                        ('created_at', models.DateTimeField(auto_now_add=True)),
                    ],
                    options={
                        'db_table': 'coupons',
                        'ordering': ['-created_at'],
                    },
                ),
                migrations.CreateModel(
                    name='CouponUsage',
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('discount_applied', models.DecimalField(decimal_places=2, max_digits=10)),
                        ('used_at', models.DateTimeField(auto_now_add=True)),
                        ('coupon', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='usages', to='promotions.coupon')),
                        ('order', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='coupon_usages', to='orders.order')),
                        ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='coupon_usages', to=settings.AUTH_USER_MODEL)),
                    ],
                    options={
                        'db_table': 'coupon_usages',
                        'ordering': ['-used_at'],
                    },
                ),
            ],
            database_operations=[],
        ),
    ]