from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [
        ('orders', '0003_move_coupons_to_promotions'),
        ('wallet', '0001_initial'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name='WalletTransaction'),
                migrations.DeleteModel(name='Wallet'),
            ],
            database_operations=[],
        )
    ]