import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cost_bot.app import ConfigError, build_report, handler, send_telegram  # noqa: E402
from cost_bot.report import (  # noqa: E402
    Periods, Report, change_text, format_report, money, services_by_cost, total_for_day,
)


def grouped(*pairs):
    return {"ResultsByTime": [{"Groups": [
        {"Keys": [name], "Metrics": {"UnblendedCost": {"Amount": str(amount), "Unit": "USD"}}} for name, amount in pairs
    ], "Total": {}}]}


def total(amount):
    return {"ResultsByTime": [{"Total": {"UnblendedCost": {"Amount": str(amount), "Unit": "USD"}}, "Groups": []}]}


class FakeCE:
    def __init__(self, day, previous, month, forecast=None, forecast_error=None):
        self.responses = [day, previous, month]
        self.forecast = forecast
        self.forecast_error = forecast_error
        self.calls = []

    def get_cost_and_usage(self, **kwargs):
        self.calls.append(("usage", kwargs))
        return self.responses[len([c for c in self.calls if c[0] == "usage"]) - 1]

    def get_cost_forecast(self, **kwargs):
        self.calls.append(("forecast", kwargs))
        if self.forecast_error:
            raise self.forecast_error
        return {"Total": {"Amount": str(self.forecast), "Unit": "USD"}}


class FakeSSM:
    def get_parameter(self, Name, WithDecryption):
        assert WithDecryption
        return {"Parameter": {"Value": "123:secret"}}


class FakeSES:
    def __init__(self):
        self.sent = []

    def send_email(self, **kwargs):
        self.sent.append(kwargs)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def standard_ce(**kw):
    return FakeCE(
        day=grouped(("Amazon Elastic Compute Cloud - Compute", "1.20"), ("Amazon Simple Storage Service", "0.30"),
                    ("AWS Cost Explorer", "0.03"), ("Tax", "0.001")),
        previous=total("1.00"),
        month=total("20.50"),
        **kw,
    )


class PeriodTests(unittest.TestCase):
    def test_mid_month(self):
        p = Periods.for_today(date(2026, 12, 3))
        self.assertEqual((p.report_day, p.previous_day), (date(2026, 12, 2), date(2026, 12, 1)))
        self.assertEqual((p.month_start, p.month_end), (date(2026, 12, 1), date(2027, 1, 1)))

    def test_first_of_month_reports_the_whole_previous_month(self):
        p = Periods.for_today(date(2026, 12, 1))
        self.assertEqual(p.report_day, date(2026, 11, 30))
        self.assertEqual((p.month_start, p.month_end), (date(2026, 11, 1), date(2026, 12, 1)))

    def test_new_year(self):
        p = Periods.for_today(date(2027, 1, 1))
        self.assertEqual((p.month_start, p.month_end), (date(2026, 12, 1), date(2027, 1, 1)))


class ReportTests(unittest.TestCase):
    def test_totals_and_ranking(self):
        resp = grouped(("AWS Lambda", "0.10"), ("Amazon Simple Storage Service", "0.50"), ("Tax", "0.001"))
        self.assertEqual(total_for_day(resp), Decimal("0.601"))
        self.assertEqual(services_by_cost(resp), [("S3", Decimal("0.50")), ("Lambda", Decimal("0.10"))])

    def test_money_and_change(self):
        self.assertEqual(money(Decimal("1234.565")), "$1,234.57")
        self.assertEqual(change_text(Decimal("1.5"), Decimal("1.0")), "up 50% from the day before")
        self.assertEqual(change_text(Decimal("0.5"), Decimal("1.0")), "down 50% from the day before")
        self.assertEqual(change_text(Decimal("0"), Decimal("0")), "same as the day before")

    def test_alerts(self):
        r = Report(day=date(2026, 12, 2), day_total=Decimal("3"), previous_day_total=Decimal("1"),
                   month_to_date=Decimal("40"), forecast=Decimal("60"),
                   monthly_budget=Decimal("50"), daily_alert=Decimal("2"))
        self.assertEqual(len(r.alerts), 2)
        self.assertIn("Forecast $60.00", r.alerts[1])
        r.month_to_date = Decimal("55")
        self.assertIn("over the monthly budget", r.alerts[1])


class BuildReportTests(unittest.TestCase):
    def test_queries_and_report(self):
        ce = standard_ce(forecast="25.00")
        r = build_report(ce, date(2026, 12, 3), monthly_budget=Decimal("50"))
        first = ce.calls[0][1]
        self.assertEqual(first["TimePeriod"], {"Start": "2026-12-02", "End": "2026-12-03"})
        self.assertEqual(first["GroupBy"][0]["Key"], "SERVICE")
        self.assertEqual(ce.calls[3][1]["TimePeriod"], {"Start": "2026-12-03", "End": "2027-01-01"})
        self.assertEqual(r.day_total, Decimal("1.531"))
        self.assertEqual(r.forecast, Decimal("45.50"))
        text = format_report(r)
        self.assertIn("Yesterday: $1.53 (up 53% from the day before)", text)
        self.assertIn("Month to date: $20.50 of $50.00 budget (41%)", text)
        self.assertIn("Forecast for December: $45.50", text)
        self.assertIn("  EC2: $1.20", text)
        self.assertNotIn("ALERT", text)

    def test_missing_forecast_is_skipped(self):
        r = build_report(standard_ce(forecast_error=RuntimeError("DataUnavailableException")), date(2026, 12, 3))
        self.assertIsNone(r.forecast)
        self.assertNotIn("Forecast", format_report(r))

    def test_no_forecast_on_the_first(self):
        ce = standard_ce(forecast="1")
        build_report(ce, date(2026, 12, 1))
        self.assertFalse([c for c in ce.calls if c[0] == "forecast"])


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.ses = FakeSES()
        self.posted = []

        def opener(req, timeout):
            self.posted.append((req.full_url, json.loads(req.data)))
            return FakeResponse(b'{"ok": true}')

        self.clients = {"ce": standard_ce(forecast="25"), "ssm": FakeSSM(), "ses": self.ses, "opener": opener}

    def tearDown(self):
        self.env.stop()

    def test_telegram_and_email(self):
        os.environ.update({"TELEGRAM_CHAT_ID": "42", "TELEGRAM_TOKEN_PARAMETER": "/cost-bot/telegram-token",
                           "EMAIL_FROM": "bot@example.com", "EMAIL_TO": "me@example.com",
                           "MONTHLY_BUDGET_USD": "30"})
        result = handler({}, None, clients=self.clients, today=date(2026, 12, 3))
        self.assertEqual(result["sent"], ["telegram", "email"])
        url, body = self.posted[0]
        self.assertEqual(url, "https://api.telegram.org/bot123:secret/sendMessage")
        self.assertEqual(body["chat_id"], "42")
        self.assertIn("Forecast for December: $45.50", body["text"])
        subject = self.ses.sent[0]["Message"]["Subject"]["Data"]
        self.assertTrue(subject.startswith("AWS cost alert: Yesterday: $1.53"), subject)

    def test_dry_run_sends_nothing(self):
        result = handler({"dry_run": True}, None, clients=self.clients, today=date(2026, 12, 3))
        self.assertEqual(result["sent"], [])
        self.assertEqual(self.posted, [])

    def test_no_destination_is_an_error(self):
        with self.assertRaises(ConfigError):
            handler({}, None, clients=self.clients, today=date(2026, 12, 3))

    def test_bad_budget(self):
        os.environ["MONTHLY_BUDGET_USD"] = "fifty"
        with self.assertRaises(ConfigError):
            handler({"dry_run": True}, None, clients=self.clients, today=date(2026, 12, 3))


class TelegramTests(unittest.TestCase):
    def test_http_error_is_explained(self):
        def opener(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"description":"Unauthorized"}'))
        with self.assertRaises(RuntimeError) as ctx:
            send_telegram("bad", "1", "hi", opener)
        self.assertIn("401", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
