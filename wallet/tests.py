from decimal import Decimal
from unittest.mock import patch
import razorpay
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from users.models import User
from wallet.models import Wallet, WalletTransaction


@override_settings(ALLOWED_HOSTS=['*'])
class WalletAPITestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            email='wallet.admin@example.com',
            name='Wallet Admin',
            password='Password123!',
            role=User.Role.ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='wallet.customer@example.com',
            name='Wallet Customer',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )
        self.other_customer = User.objects.create_user(
            email='wallet.other@example.com',
            name='Wallet Other',
            password='Password123!',
            role=User.Role.CUSTOMER,
            is_verified=True,
        )

    def test_wallet_credit_debit_validation_guards(self):
        wallet, _ = Wallet.objects.get_or_create(user=self.customer)
        with self.assertRaises(ValidationError):
            wallet.credit(Decimal('0.00'), source=WalletTransaction.TransactionSource.TOP_UP)
        with self.assertRaises(ValidationError):
            wallet.debit(Decimal('0.00'), source=WalletTransaction.TransactionSource.ORDER_PAYMENT)
        with self.assertRaises(ValidationError):
            wallet.debit(Decimal('100.00'), source=WalletTransaction.TransactionSource.ORDER_PAYMENT)

        wallet.credit(Decimal('1000.00'), source=WalletTransaction.TransactionSource.TOP_UP, reference_id='REF1')
        wallet.debit(Decimal('350.00'), source=WalletTransaction.TransactionSource.ORDER_PAYMENT, reference_id='ORD1')
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal('650.00'))
        self.assertEqual(wallet.transactions.count(), 2)

    def test_customer_wallet_balance_and_filtered_transactions(self):
        self.client.force_authenticate(user=self.customer)
        bal_res = self.client.get(reverse('wallet-balance'))
        self.assertEqual(bal_res.status_code, status.HTTP_200_OK)
        self.assertEqual(bal_res.data['data']['balance'], '0.00')
        self.assertEqual(bal_res.data['data']['currency'], 'INR')

        wallet = Wallet.objects.get(user=self.customer)
        wallet.credit(Decimal('500.00'), source=WalletTransaction.TransactionSource.TOP_UP, reference_id='TOP1')
        wallet.debit(Decimal('100.00'), source=WalletTransaction.TransactionSource.ORDER_PAYMENT, reference_id='ORD1')

        tx_res = self.client.get(reverse('wallet-transactions') + '?type=CREDIT&source=TOP_UP')
        self.assertEqual(tx_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(tx_res.data['results']), 1)
        self.assertEqual(tx_res.data['results'][0]['amount'], '500.00')

    @patch('wallet.views.razorpay_client')
    def test_topup_create_order_validation_and_success(self, mock_rzp):
        mock_rzp.order.create.return_value = {'id': 'order_mock_wal_1'}
        self.client.force_authenticate(user=self.customer)
        url = reverse('wallet-topup-create-order')

        bad_res = self.client.post(url, {'amount': '5.00'}, format='json')
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)
        mock_rzp.order.create.assert_not_called()

        ok_res = self.client.post(url, {'amount': '250.00'}, format='json')
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_res.data['data']['razorpay_order_id'], 'order_mock_wal_1')
        self.assertEqual(mock_rzp.order.create.call_args[0][0]['amount'], 25000)

    @patch('wallet.views.send_dynamic_email')
    @patch('wallet.views.razorpay_client')
    def test_topup_verify_signature_cross_user_and_replay_protection(self, mock_rzp, mock_email):
        self.client.force_authenticate(user=self.customer)
        url = reverse('wallet-topup-verify')

        # 1. Invalid signature -> 400
        mock_rzp.utility.verify_payment_signature.side_effect = razorpay.errors.SignatureVerificationError('bad sig')
        bad_sig = self.client.post(
            url,
            {'razorpay_order_id': 'order_1', 'razorpay_payment_id': 'pay_1', 'razorpay_signature': 'bad'},
            format='json',
        )
        self.assertEqual(bad_sig.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. Valid signature, but order belongs to another user -> 403
        mock_rzp.utility.verify_payment_signature.side_effect = None
        mock_rzp.order.fetch.return_value = {
            'amount': 50000,
            'notes': {'type': 'WALLET_TOPUP', 'user_id': str(self.other_customer.id)},
        }
        idor_res = self.client.post(
            url,
            {'razorpay_order_id': 'order_other', 'razorpay_payment_id': 'pay_other', 'razorpay_signature': 'sig'},
            format='json',
        )
        self.assertEqual(idor_res.status_code, status.HTTP_403_FORBIDDEN)

        # 3. Valid top-up verify -> 200 & wallet credited ₹500.00
        mock_rzp.order.fetch.return_value = {
            'amount': 50000,
            'notes': {'type': 'WALLET_TOPUP', 'user_id': str(self.customer.id)},
        }
        ok_res = self.client.post(
            url,
            {'razorpay_order_id': 'order_ok', 'razorpay_payment_id': 'pay_ok', 'razorpay_signature': 'sig_ok'},
            format='json',
        )
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_res.data['data']['balance'], '500.00')
        self.assertEqual(ok_res.data['data']['amount_credited'], '500.00')
        mock_email.assert_called_once()

        # 4. Replay same order/payment -> 400 & balance unchanged
        replay_res = self.client.post(
            url,
            {'razorpay_order_id': 'order_ok', 'razorpay_payment_id': 'pay_ok', 'razorpay_signature': 'sig_ok'},
            format='json',
        )
        self.assertEqual(replay_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Wallet.objects.get(user=self.customer).balance, Decimal('500.00'))

    def test_admin_wallet_audit_and_rbac(self):
        wallet, _ = Wallet.objects.get_or_create(user=self.customer)
        wallet.credit(Decimal('300.00'), source=WalletTransaction.TransactionSource.TOP_UP, reference_id='TOP_AUD')

        admin_url = reverse('admin-wallet-transactions-list')
        self.assertEqual(self.client.get(admin_url).status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get(admin_url).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get(reverse('wallet-balance')).status_code, status.HTTP_403_FORBIDDEN)

        ok_res = self.client.get(f"{admin_url}?user_id={self.customer.id}&type=CREDIT")
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(ok_res.data['results']), 1)

        bad_res = self.client.get(f"{admin_url}?user_id=abc")
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('wallet.views.razorpay_client')
    def test_inactive_wallet_blocks_debit_and_topup_but_allows_refund_credit(self, mock_rzp):
        wallet, _ = Wallet.objects.get_or_create(user=self.customer)
        wallet.credit(Decimal('500.00'), source=WalletTransaction.TransactionSource.TOP_UP, reference_id='TOP_INIT')
        wallet.is_active = False
        wallet.save(update_fields=['is_active'])

        # Deactivated wallet cannot be debited
        with self.assertRaises(ValidationError):
            wallet.debit(
                Decimal('100.00'),
                source=WalletTransaction.TransactionSource.ORDER_PAYMENT,
                reference_id='ORD_DISABLED',
            )

        # Deactivated wallet cannot initiate Razorpay top-up
        self.client.force_authenticate(user=self.customer)
        topup_res = self.client.post(reverse('wallet-topup-create-order'), {'amount': '250.00'}, format='json')
        self.assertEqual(topup_res.status_code, status.HTTP_400_BAD_REQUEST)
        mock_rzp.order.create.assert_not_called()

        # Refund credits still succeed even if wallet is deactivated
        wallet.credit(Decimal('150.00'), source=WalletTransaction.TransactionSource.ORDER_REFUND, reference_id='ORD_REF')
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal('650.00'))