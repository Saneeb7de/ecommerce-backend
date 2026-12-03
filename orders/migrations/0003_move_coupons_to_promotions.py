import django.db.models.deletion
from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [
        ('orders', '0002_coupon_returnrequest_reason_type_and_more'),
        ('promotions', '0001_initial'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="order",
                    name="coupon",
                    field=models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name='orders',
                        to='promotions.coupon',
                    ),
                ),
                migrations.DeleteModel(name="CouponUsage"),
                migrations.DeleteModel(name="Coupon"),
            ],
            database_operations=[],
        ),
    ]