from django.urls import path
from .views import OrderReturnRequestView, AdminReturnModerateView, AdminReturnRequestListView, AdminReturnRequestDetailView

urlpatterns = [
    path('orders/<str:identifier>/return', OrderReturnRequestView.as_view(), name='order-return'),
    path('admin/returns/<int:pk>/status', AdminReturnModerateView.as_view(), name='admin-return-moderate'),
    path('admin/returns', AdminReturnRequestListView.as_view(), name='admin-return-list'),
    path('admin/returns/<int:pk>', AdminReturnRequestDetailView.as_view(), name='admin-return-detail'),
]