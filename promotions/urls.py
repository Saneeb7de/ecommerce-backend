from django.urls import path
from .views import AdminCouponDetailView, CustomerEligibleCouponsView, AdminCouponListCreateView

urlpatterns = [
    path('admin/coupons', AdminCouponListCreateView.as_view(), name='admin-coupon-list-create'),
    path('admin/coupons/<int:pk>', AdminCouponDetailView.as_view(), name='admin-coupon-detail'),
    path('promotions/coupons', CustomerEligibleCouponsView.as_view(), name='customer-eligible-coupons'),
]