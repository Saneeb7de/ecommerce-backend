from django.db import models
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from orders.models import Coupon
from .serializers import AdminCouponDetailSerializer, CouponSerializer, CustomerCouponSerializer
from users.pagination import StandardResultsSetPagination
from users.permissions import IsAdmin, IsCustomer

# Create your views here.
class AdminCouponListCreateView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        queryset = Coupon.objects.all().order_by('-created_at')

        is_active_param = request.query_params.get('is_active')
        if is_active_param is not None:
            if is_active_param.lower() in ['true', '1']:
                queryset = queryset.filter(is_active=True)
            elif is_active_param.lower() in ['false', '0']:
                queryset = queryset.filter(is_active=False)

        search_query = request.query_params.get('search') or request.query_params.get('q')
        if search_query:
            queryset = queryset.filter(code__icontains=search_query.strip())

        discount_type = request.query_params.get('discount_type')
        if discount_type:
            queryset = queryset.filter(discount_type=discount_type.upper())

        paginator = StandardResultsSetPagination()
        paginated_coupons = paginator.paginate_queryset(queryset, request)
        serializer = CouponSerializer(paginated_coupons, many=True)
        return paginator.get_paginated_response(serializer.data)


    def post(self, request):
        serializer = CouponSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST
            )

        coupon = serializer.save()
        return Response(
            {
                "success": True,
                "message": f"Promotional coupon '{coupon.code}' created successfully.",
                "data": serializer.data
            },
            status=status.HTTP_201_CREATED
        )


class AdminCouponDetailView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request, pk):
        coupon = get_object_or_404(Coupon, pk=pk)
        serializer = AdminCouponDetailSerializer(coupon)
        return Response(
            {
                "success": True,
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )

    def put(self, request, pk):
        return self._update(request, pk, partial=True)
    def patch(self, request, pk):
        return self._update(request, pk, partial=True)

    def _update(self, request, pk, partial):
        coupon = get_object_or_404(Coupon, pk=pk)
        serializer = CouponSerializer(coupon, data=request.data, partial=partial)
        if not serializer.is_valid():
            return Response(
                {
                    "success": False,
                    "errors": serializer.errors
                },
                status=status.HTTP_400_BAD_REQUEST
            )
        serializer.save()
        return Response(
            {
                "success": True,
                "message": f"Promotional coupon '{coupon.code}' updated successfully.",
                "data": serializer.data
            },
            status=status.HTTP_200_OK
        )
    
    def delete(self, request, pk):
        coupon = get_object_or_404(Coupon, pk=pk)
        if not coupon.is_active:
            return Response(
                {
                    "success": False,
                    "message": f"Coupon '{coupon.code}' is already inactive."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        coupon.is_active = False
        coupon.save(update_fields=['is_active'])
        return Response(
            {
                "success": True,
                "message": f"Coupon '{coupon.code}' deactivated successfully. It can no longer be redeemed."
            },
            status=status.HTTP_200_OK
        )


class CustomerEligibleCouponsView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        now = timezone.now()
        queryset = Coupon.objects.filter(is_active=True, start_date__lte=now, end_date__gte=now, times_used__lt=models.F('usage_limit')).order_by(
            '-created_at'
        )
        
        paginator = StandardResultsSetPagination()
        paginated_result = paginator.paginate_queryset(queryset, request)
        serializer = CustomerCouponSerializer(paginated_result, many=True, context={'request': request})
        return paginator.get_paginated_response(serializer.data)