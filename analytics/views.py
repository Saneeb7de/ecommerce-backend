from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import models
from django.db.models.functions import TruncDate, TruncMonth
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from catalog.models import Inventory
from orders.models import Order
from returns.models import ReturnRequest
from users.models import User
from users.permissions import IsAdmin

class AdminDashboardMetricsView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        valid_periods = ['all', 'today', '7d', '30d']
        period_param = request.query_params.get('period')

        if period_param is not None:
            period = period_param.lower().strip()
            if period not in valid_periods:
                return Response(
                    {
                        "success": False,
                        "message": f"Invalid period '{period_param}'. Valid options are: {valid_periods}"
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            period = 'all'

        cache_key = f"dashboard:metrics:{period}"
        cached_response = cache.get(cache_key)
        if cached_response:
            return Response(cached_response, status=status.HTTP_200_OK)

        now = timezone.now()

        date_filter = models.Q()
        if period == 'today':
            today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            date_filter = models.Q(created_at__gte=today_start)
        elif period == '7d':
            date_filter = models.Q(created_at__gte=now - timedelta(days=7))
        elif period == '30d':
            date_filter = models.Q(created_at__gte=now - timedelta(days=30))
            

        valid_orders = (
            Order.objects.filter(date_filter)
            .exclude(status=Order.OrderStatus.CANCELLED)
            .exclude(payment_status__in=[Order.PaymentStatus.FAILED, Order.PaymentStatus.REFUNDED])
            .filter(
                ~models.Q(status=Order.OrderStatus.RETURNED)
                | models.Q(return_request__return_type=ReturnRequest.ReturnType.REPLACEMENT)
            )
        )

        booked_sales_agg = valid_orders.aggregate(total=models.Sum('grand_total'))
        booked_sales = booked_sales_agg['total'] or Decimal('0.00')

        collected_cash_agg  = valid_orders.filter(payment_status=Order.PaymentStatus.COMPLETED).aggregate(
            total=models.Sum('grand_total')
        )
        collected_cash = collected_cash_agg['total'] or Decimal(0.00)

        scoped_orders = Order.objects.filter(date_filter)
        totol_orders = scoped_orders.count()
        pending_orders = scoped_orders.filter(status__in=[Order.OrderStatus.PENDING, Order.OrderStatus.CONFIRMED]).count()
        in_transit_orders = scoped_orders.filter(
            status__in=[Order.OrderStatus.SHIPPED, Order.OrderStatus.OUT_FOR_DELIVERY]
        ).count()
        delivered_orders = scoped_orders.filter(status=Order.OrderStatus.DELIVERED).count()
        cancelled_orders = scoped_orders.filter(status=Order.OrderStatus.CANCELLED).count()
        returned_orders = scoped_orders.filter(status=Order.OrderStatus.RETURNED).count()

        total_customers = User.objects.filter(role=User.Role.CUSTOMER).count()
        active_customers = User.objects.filter(role=User.Role.CUSTOMER, is_active=True).count()
        new_customers_last_30_days = User.objects.filter(
            role=User.Role.CUSTOMER,
            created_at__gte=now - timedelta(days=30)
        ).count()
        new_customers_in_period = User.objects.filter(
            role=User.Role.CUSTOMER).filter(date_filter).count() if period != 'all' else total_customers
        active_inventories = Inventory.objects.filter(
            variant__is_active=True,
            variant__product__is_deleted=False,
            variant__product__is_published=True,
            variant__product__category__is_active=True,
        )
        low_stock_count = active_inventories.filter(quantity__lte=models.F('low_stock_threshold'), quantity__gt=0).count()
        out_of_stock_count = active_inventories.filter(quantity=0).count()

        pending_returns = ReturnRequest.objects.filter(status=ReturnRequest.ReturnStatus.PENDING).count()


        response_payload = {
            "success": True,
            "data": {
                "period": period,
                "revenue": {
                    "booked_sales": str(booked_sales.quantize(Decimal('0.01'))),
                    "collected_cash": str(collected_cash.quantize(Decimal('0.01'))),
                    "currency": "INR"
                },
                "orders": {
                    "total_orders": totol_orders,
                    "pending_orders": pending_orders,
                    "in_transit_orders": in_transit_orders,
                    "delivered_orders": delivered_orders,
                    "cancelled_orders": cancelled_orders,
                    "returned_orders": returned_orders,
                },
                "customers": {
                    "total_customers": total_customers,
                    "active_customers": active_customers,
                    "new_customers_in_period": new_customers_in_period,
                    "new_customers_last_30_days": new_customers_last_30_days
                },
                "inventory": {
                    "low_stock_variants": low_stock_count,
                    "out_of_stock_variants": out_of_stock_count
                },
                "returns": {
                    "pending_returns": pending_returns
                }
            }
        }
        cache.set(cache_key, response_payload, timeout=60)
        
        return Response(response_payload, status=status.HTTP_200_OK)
    

class AdminDashboardSalesChartView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        valid_timelines = ['week', 'month', 'year']
        timeline_param = request.query_params.get('timeline')
        if timeline_param is not None:
            timeline = timeline_param.lower().strip()
            if timeline not in valid_timelines:
                return Response(
                    {
                        "success": False,
                        "message": f"Invalid timeline '{timeline_param}'. Valid options are: {valid_timelines}"
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            timeline = 'week'
        cache_key = f"dashboard:sales_chart:{timeline}"
        cached_response = cache.get(cache_key)
        if cached_response is not None:
            return Response(cached_response, status=status.HTTP_200_OK)

        now = timezone.now()

        valid_orders = (
            Order.objects.exclude(status=Order.OrderStatus.CANCELLED)
            .exclude(payment_status__in=[Order.PaymentStatus.FAILED, Order.PaymentStatus.REFUNDED])
            .filter(
                ~models.Q(status=Order.OrderStatus.RETURNED)
                | models.Q(return_request__return_type=ReturnRequest.ReturnType.REPLACEMENT)
            )
        )

        chart_data = []
        total_period_revenue = Decimal('0.00')
        total_period_orders = 0

        if timeline in ['week', 'month']:
            days_count = 7 if timeline == 'week' else 30
            start_date = (now - timedelta(days=days_count - 1)).date()
            end_date = now.date()

            aggregated_orders_queryset = (
                valid_orders.filter(created_at__date__gte=start_date).annotate(
                    period=TruncDate('created_at')).values('period').annotate(
                        revenue=models.Sum('grand_total'), orders_count=models.Count('id'))
            )
            sales_by_date_lookup  = {row['period']: row for row in aggregated_orders_queryset if row.get('period')}

            current_calendar_date = start_date
            while current_calendar_date <= end_date:
                sales_row = sales_by_date_lookup.get(current_calendar_date)
                revenue_amount = sales_row['revenue'] if sales_row else Decimal('0.00')
                orders_count = sales_row['orders_count'] if sales_row else 0

                total_period_revenue += revenue_amount
                total_period_orders += orders_count

                chart_data.append({
                    "date": current_calendar_date.strftime('%Y-%m-%d'),
                    "revenue": str(revenue_amount.quantize(Decimal('0.01'))),
                    "orders_count": orders_count 
                })
                current_calendar_date += timedelta(days=1)

        else:
            current_year = now.year
            current_month = now.month
            twelve_month_intervals = []

            for month_offset in range(11, -1, -1):
                target_month = current_month - month_offset
                target_year = current_year
                while target_month <= 0:
                    target_month +=12
                    target_year -= 1
                formatted_month_string = f"{target_year}-{target_month:02d}"
                twelve_month_intervals.append((formatted_month_string, target_year, target_month))

            earliest_year = twelve_month_intervals[0][1]
            earliest_month = twelve_month_intervals[0][2]
            start_datetime = now.replace(year=earliest_year, month=earliest_month,day=1, hour=0, minute=0, second=0, microsecond=0)

            aggregated_orders_queryset = (
                valid_orders.filter(created_at__gte=start_datetime).annotate(period=TruncMonth('created_at')).values('period')
                .annotate(revenue=models.Sum('grand_total'), orders_count=models.Count('id'))
            )
            sales_by_month_lookup = {
                row['period'].strftime('%Y-%m'): row
                for row in aggregated_orders_queryset if row.get('period')
            }

            for formatted_month_string, _, _ in twelve_month_intervals:
                sales_row = sales_by_month_lookup.get(formatted_month_string)
                revenue_amount = sales_row['revenue'] if sales_row else Decimal('0.00')
                orders_count = sales_row['orders_count'] if sales_row else 0

                total_period_revenue += revenue_amount
                total_period_orders += orders_count

                chart_data.append({
                    "date": formatted_month_string,
                    "revenue": str(revenue_amount.quantize(Decimal('0.01'))),
                    "orders_count": orders_count
                })

        response_payload = {
            "success": True,
            "data": {
                "timeline": timeline,
                "summary": {
                    "total_revenue": str(total_period_revenue.quantize(Decimal('0.01'))),
                    "total_orders": total_period_orders
                },
                "chart_data": chart_data
            }
        }

        cache.set(cache_key, response_payload, timeout=60)

        return Response(response_payload, status=status.HTTP_200_OK)