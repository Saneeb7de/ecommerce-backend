from django.db import migrations

class Migration(migrations.Migration):
    dependencies = [
        ('orders', '0004_move_wallet_to_wallet'),
        ('returns', '0001_initial'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name='ReturnRequest'),
            ],
            database_operations=[],
        ),
    ]