"""Lambda entry point: fetch yesterday's AWS costs and send a summary."""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from .report import Periods, Report, format_report, services_by_cost, total_for_day

log = logging.getLogger()
log.setLevel(logging.INFO)

METRIC = "UnblendedCost"


class ConfigError(Exception):
    pass


def _decimal_env(name: str) -> Decimal | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from None
    return value if value > 0 else None


def build_report(ce, today: date, monthly_budget: Decimal | None = None, daily_alert: Decimal | None = None) -> Report:
    p = Periods.for_today(today)

    day = ce.get_cost_and_usage(
        TimePeriod={"Start": p.report_day.isoformat(), "End": p.today.isoformat()},
        Granularity="DAILY",
        Metrics=[METRIC],
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
    )
    previous = ce.get_cost_and_usage(
        TimePeriod={"Start": p.previous_day.isoformat(), "End": p.report_day.isoformat()},
        Granularity="DAILY",
        Metrics=[METRIC],
    )
    month = ce.get_cost_and_usage(
        TimePeriod={"Start": p.month_start.isoformat(), "End": p.today.isoformat()},
        Granularity="MONTHLY",
        Metrics=[METRIC],
    )
    month_to_date = total_for_day(month)

    forecast = None
    if p.today < p.month_end:
        try:
            resp = ce.get_cost_forecast(
                TimePeriod={"Start": p.today.isoformat(), "End": p.month_end.isoformat()},
                Metric="UNBLENDED_COST",
                Granularity="MONTHLY",
            )
            forecast = month_to_date + Decimal(resp["Total"]["Amount"])
        except Exception as e:  # new accounts have no history to forecast from
            log.info("No forecast available: %s", e)

    return Report(
        day=p.report_day,
        day_total=total_for_day(day),
        previous_day_total=total_for_day(previous),
        month_to_date=month_to_date,
        forecast=forecast,
        services=services_by_cost(day),
        monthly_budget=monthly_budget,
        daily_alert=daily_alert,
    )


def send_telegram(token: str, chat_id: str, text: str, opener: Callable = urllib.request.urlopen) -> None:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": text, "disable_web_page_preview": True}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener(req, timeout=10) as resp:
            body = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Telegram rejected the message ({e.code}): {detail}") from None
    if not body.get("ok", False):
        raise RuntimeError(f"Telegram did not accept the message: {body}")


def send_email(ses, sender: str, recipient: str, subject: str, text: str) -> None:
    ses.send_email(
        Source=sender,
        Destination={"ToAddresses": [recipient]},
        Message={"Subject": {"Data": subject}, "Body": {"Text": {"Data": text}}},
    )


def handler(event: dict, context: Any, clients: dict | None = None, today: date | None = None) -> dict:
    """Scheduled by EventBridge. `clients` and `today` exist so tests can inject fakes."""
    clients = clients or _aws_clients()
    today = today or datetime.now(timezone.utc).date()

    report = build_report(
        clients["ce"],
        today,
        monthly_budget=_decimal_env("MONTHLY_BUDGET_USD"),
        daily_alert=_decimal_env("DAILY_ALERT_USD"),
    )
    text = format_report(report)
    log.info("Report:\n%s", text)

    if event.get("dry_run"):
        return {"sent": [], "text": text, "alerts": report.alerts}

    sent = []
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    token_param = os.environ.get("TELEGRAM_TOKEN_PARAMETER", "").strip()
    if chat_id and token_param:
        token = clients["ssm"].get_parameter(Name=token_param, WithDecryption=True)["Parameter"]["Value"]
        send_telegram(token, chat_id, text, clients.get("opener", urllib.request.urlopen))
        sent.append("telegram")

    sender = os.environ.get("EMAIL_FROM", "").strip()
    recipient = os.environ.get("EMAIL_TO", "").strip()
    if sender and recipient:
        subject = ("AWS cost alert: " if report.alerts else "AWS cost: ") + text.splitlines()[1]
        send_email(clients["ses"], sender, recipient, subject, text)
        sent.append("email")

    if not sent:
        raise ConfigError("No destination configured. Set TELEGRAM_CHAT_ID and TELEGRAM_TOKEN_PARAMETER, "
                          "or EMAIL_FROM and EMAIL_TO.")
    return {"sent": sent, "alerts": report.alerts}


def _aws_clients() -> dict:
    import boto3  # available in the Lambda runtime

    return {
        # Cost Explorer is a global service served from us-east-1
        "ce": boto3.client("ce", region_name="us-east-1"),
        "ssm": boto3.client("ssm"),
        "ses": boto3.client("ses"),
    }
