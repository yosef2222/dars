from decimal import Decimal
from django.db.models import F, Sum
from .models import AccrualAdjustment, TeacherAccrual


def booking_balance(booking_id):
    base = TeacherAccrual.objects.filter(booking_id=booking_id).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    adjustment = AccrualAdjustment.objects.filter(correction__outcome__booking_id=booking_id).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    return base + adjustment


def earnings_totals(teacher):
    totals = {}
    sources = [(TeacherAccrual.objects.filter(teacher=teacher), "booking__is_demo", "initial"),
        (AccrualAdjustment.objects.filter(teacher=teacher), "correction__outcome__booking__is_demo", "adjustments")]
    for query, demo_field, kind in sources:
        for row in query.annotate(is_demo=F(demo_field)).values("currency", "is_demo").annotate(total=Sum("amount")):
            key = row["currency"], row["is_demo"]
            entry = totals.setdefault(key, {"currency": key[0], "is_demo": key[1], "initial": Decimal("0"), "adjustments": Decimal("0")})
            entry[kind] += row["total"]
    return [{**row, "total": row["initial"] + row["adjustments"]} for _, row in sorted(totals.items())]
