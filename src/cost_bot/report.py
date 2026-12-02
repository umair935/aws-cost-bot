"""Turns Cost Explorer responses into a short daily report. No AWS calls here."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal


@dataclass
class Periods:
    """Date ranges for Cost Explorer. End dates are exclusive, as the API expects."""

    report_day: date        # the day being reported (yesterday)
    previous_day: date
    month_start: date       # first day of the report day's month
    month_end: date         # first day of the next month
    today: date

    @classmethod
    def for_today(cls, today: date) -> "Periods":
        report_day = today - timedelta(days=1)
        month_start = report_day.replace(day=1)
        month_end = (month_start + timedelta(days=32)).replace(day=1)
        return cls(report_day, report_day - timedelta(days=1), month_start, month_end, today)


@dataclass
class Report:
    day: date
    day_total: Decimal
    previous_day_total: Decimal
    month_to_date: Decimal
    forecast: Decimal | None
    services: list[tuple[str, Decimal]] = field(default_factory=list)
    monthly_budget: Decimal | None = None
    daily_alert: Decimal | None = None

    @property
    def alerts(self) -> list[str]:
        out = []
        if self.daily_alert is not None and self.day_total > self.daily_alert:
            out.append(f"Yesterday's spend {money(self.day_total)} is above your daily alert of {money(self.daily_alert)}.")
        if self.monthly_budget is not None:
            if self.month_to_date > self.monthly_budget:
                out.append(f"Month-to-date spend {money(self.month_to_date)} is over the monthly budget of {money(self.monthly_budget)}.")
            elif self.forecast is not None and self.forecast > self.monthly_budget:
                out.append(f"Forecast {money(self.forecast)} will go over the monthly budget of {money(self.monthly_budget)}.")
        return out


def money(value: Decimal) -> str:
    return f"${value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,}"


def total_for_day(response: dict) -> Decimal:
    """Sum of UnblendedCost across all result buckets."""
    total = Decimal("0")
    for bucket in response.get("ResultsByTime", []):
        if "Groups" in bucket and bucket["Groups"]:
            for g in bucket["Groups"]:
                total += Decimal(g["Metrics"]["UnblendedCost"]["Amount"])
        else:
            total += Decimal(bucket.get("Total", {}).get("UnblendedCost", {}).get("Amount", "0"))
    return total


def services_by_cost(response: dict, limit: int = 5, min_amount: Decimal = Decimal("0.005")) -> list[tuple[str, Decimal]]:
    totals: dict[str, Decimal] = {}
    for bucket in response.get("ResultsByTime", []):
        for g in bucket.get("Groups", []):
            name = g["Keys"][0]
            totals[name] = totals.get(name, Decimal("0")) + Decimal(g["Metrics"]["UnblendedCost"]["Amount"])
    ranked = sorted(((n, a) for n, a in totals.items() if a >= min_amount), key=lambda x: x[1], reverse=True)
    return [(short_service_name(n), a) for n, a in ranked[:limit]]


_SHORT_NAMES = {
    "Amazon Elastic Compute Cloud - Compute": "EC2",
    "EC2 - Other": "EC2 other (EBS, NAT, IPs)",
    "Amazon Simple Storage Service": "S3",
    "Amazon Relational Database Service": "RDS",
    "Amazon CloudFront": "CloudFront",
    "AWS Lambda": "Lambda",
    "Amazon Virtual Private Cloud": "VPC",
    "Amazon Route 53": "Route 53",
    "AWS Cost Explorer": "Cost Explorer",
    "Amazon DynamoDB": "DynamoDB",
    "Amazon Elastic Container Service": "ECS",
    "Amazon Elastic Load Balancing": "Load Balancing",
    "AmazonCloudWatch": "CloudWatch",
}


def short_service_name(name: str) -> str:
    return _SHORT_NAMES.get(name, name)


def change_text(today: Decimal, before: Decimal) -> str:
    if before == 0:
        return "no spend the day before" if today > 0 else "same as the day before"
    pct = (today - before) / before * 100
    if abs(pct) < Decimal("0.5"):
        return "about the same as the day before"
    direction = "up" if pct > 0 else "down"
    return f"{direction} {abs(pct).quantize(Decimal('1'), rounding=ROUND_HALF_UP)}% from the day before"


def format_report(r: Report) -> str:
    lines = [f"AWS cost for {r.day.strftime('%a %d %b %Y')}"]
    lines.append(f"Yesterday: {money(r.day_total)} ({change_text(r.day_total, r.previous_day_total)})")
    mtd = f"Month to date: {money(r.month_to_date)}"
    if r.monthly_budget:
        pct = (r.month_to_date / r.monthly_budget * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        mtd += f" of {money(r.monthly_budget)} budget ({pct}%)"
    lines.append(mtd)
    if r.forecast is not None:
        lines.append(f"Forecast for {r.day.strftime('%B')}: {money(r.forecast)}")
    if r.services:
        lines.append("")
        lines.append("Top services yesterday:")
        lines.extend(f"  {name}: {money(amount)}" for name, amount in r.services)
    if r.alerts:
        lines.append("")
        lines.extend(f"ALERT: {a}" for a in r.alerts)
    return "\n".join(lines)
