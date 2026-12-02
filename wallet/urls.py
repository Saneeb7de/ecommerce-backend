from django.urls import path

from wallet.views import AdminWalletTransactionListView, WalletBalanceView, WalletTopUpCreateOrderView, WalletTopUpVerifyView, WalletTransactionListView


urlpatterns = [
    path('wallet/balance', WalletBalanceView.as_view(), name='wallet-balance'),
    path('wallet/transactions', WalletTransactionListView.as_view(), name='wallet-transactions'),
    path('wallet/topup/create-order', WalletTopUpCreateOrderView.as_view(), name='wallet-topup-create-order'),
    path('wallet/topup/verify', WalletTopUpVerifyView.as_view(), name='wallet-topup-verify'),
    path('admin/wallet-transactions', AdminWalletTransactionListView.as_view(), name='admin-wallet-transactions-list'),
]