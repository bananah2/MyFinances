import unittest
from datetime import date

from django.test import SimpleTestCase

from backend.core.service.invoices.recurring.schedules.date_handlers import (
    get_monthly_cron,
    get_schedule_cron,
    get_weekly_cron,
    get_yearly_cron,
)
from backend.core.service.invoices.recurring.validate.frequencies import validate_and_update_frequency
from backend.finance.models import InvoiceRecurringProfile


class MonthlyCronTests(SimpleTestCase):
    def test_day_of_month_is_put_into_cron_expression(self):
        response = get_monthly_cron(day_of_month=15)

        self.assertTrue(response.success)
        self.assertEqual(response.response, "0 7 15 * ? *")

    def test_day_of_month_has_priority_over_date(self):
        response = get_monthly_cron(day_of_month=3, date=date(2024, 6, 20))

        self.assertEqual(response.response, "0 7 3 * ? *")

    def test_falls_back_to_day_and_month_of_date(self):
        response = get_monthly_cron(date=date(2024, 6, 20))

        self.assertTrue(response.success)
        self.assertEqual(response.response, "0 7 20 6 ? *")

    def test_without_any_input_fails_with_message(self):
        response = get_monthly_cron()

        self.assertTrue(response.failed)
        self.assertEqual(response.error, "Invalid input for monthly cron")


class WeeklyCronTests(SimpleTestCase):
    def test_day_index_is_shifted_to_aws_numbering(self):
        # AWS EventBridge numbers days 1-7, the project stores 0-6
        self.assertEqual(get_weekly_cron(0).response, "0 7 ? * 1 *")
        self.assertEqual(get_weekly_cron(6).response, "0 7 ? * 7 *")

    def test_out_of_range_or_wrong_type_is_rejected(self):
        for invalid in (-1, 7, None, "2", 2.0):
            with self.subTest(day_of_week=invalid):
                response = get_weekly_cron(invalid)  # type: ignore[arg-type]
                self.assertTrue(response.failed)
                self.assertEqual(response.error, "Invalid input for weekly cron")


class YearlyCronTests(SimpleTestCase):
    def test_valid_day_and_month(self):
        response = get_yearly_cron(day_of_month=25, month=12)

        self.assertTrue(response.success)
        self.assertEqual(response.response, "0 7 25 12 ? *")

    def test_boundaries_are_inclusive(self):
        self.assertTrue(get_yearly_cron(1, 1).success)
        self.assertTrue(get_yearly_cron(31, 12).success)

    def test_values_outside_calendar_are_rejected(self):
        for day, month in ((0, 5), (32, 5), (5, 0), (5, 13)):
            with self.subTest(day=day, month=month):
                response = get_yearly_cron(day, month)
                self.assertTrue(response.failed)
                self.assertEqual(response.error, "Invalid input for yearly cron")


class ScheduleCronDispatchTests(SimpleTestCase):
    def test_monthly_is_dispatched(self):
        response = get_schedule_cron("monthly", day_of_month=10)

        self.assertTrue(response.success)
        self.assertEqual(response.response, "0 7 10 * ? *")

    def test_weekly_is_dispatched(self):
        response = get_schedule_cron("weekly", day_of_week=2)

        self.assertTrue(response.success)
        self.assertEqual(response.response, "0 7 ? * 3 *")

    def test_yearly_is_dispatched(self):
        response = get_schedule_cron("yearly", day_of_month=1, month=4)

        self.assertTrue(response.success)
        self.assertEqual(response.response, "0 7 1 4 ? *")

    def test_yearly_requires_both_day_and_month(self):
        for kwargs in ({"day_of_month": 1}, {"month": 4}, {}):
            with self.subTest(kwargs=kwargs):
                response = get_schedule_cron("yearly", **kwargs)
                self.assertTrue(response.failed)
                self.assertEqual(response.error, "Day of month and month are required for yearly frequency")

    def test_unknown_frequency_is_rejected(self):
        response = get_schedule_cron("daily", day_of_month=1)

        self.assertTrue(response.failed)
        self.assertEqual(response.error, "Invalid frequency type")

    def test_sub_service_error_is_propagated(self):
        response = get_schedule_cron("weekly", day_of_week=99)

        self.assertTrue(response.failed)
        self.assertEqual(response.error, "Invalid input for weekly cron")


class KnownCronBugsTests(SimpleTestCase):
    """
    These tests describe the *expected* behaviour and currently FAIL against the implementation
    (hence ``expectedFailure``). The form (``frequency.html``) and ``validate_and_update_frequency``
    produce values that ``get_schedule_cron`` cannot turn into a schedule.
    Once the bugs are fixed, unittest will report "unexpected success" and the decorator should be removed.
    """

    @unittest.expectedFailure
    def test_sunday_from_the_form_creates_a_weekly_schedule(self):
        # The form sends Monday=1 ... Sunday=7 (day_to_number_monday) and the validator accepts "7",
        # but get_weekly_cron only allows 0-6, so a profile set to Sunday can never be scheduled.
        self.assertTrue(get_schedule_cron("weekly", day_of_week=7).success)

    @unittest.expectedFailure
    def test_last_day_of_month_minus_one_produces_valid_aws_cron(self):
        # -1 is accepted by the validator and the form,
        # but the cron becomes "0 7 -1 * ? *", which EventBridge rejects (it expects "L").
        # (Even earlier, InvoiceRecurringProfile.day_of_month is a PositiveSmallIntegerField, so saving -1 hits a DB CHECK.)
        response = get_schedule_cron("monthly", day_of_month=-1)

        self.assertTrue(response.success)
        self.assertNotIn("-1", response.response)

    @unittest.expectedFailure
    def test_day_zero_of_month_is_rejected_before_it_reaches_cron(self):
        # There is no day 0 in a month, but the form pattern and validate_and_update_frequency accept "0"
        # (the range check is -1..28), the profile is saved, and get_monthly_cron then fails because
        # `if day_of_month:` treats 0 as "no value". The input must be rejected by the validator instead.
        profile = InvoiceRecurringProfile()

        response = validate_and_update_frequency(profile, "monthly", "", "0", "")

        self.assertTrue(response.failed)
        self.assertEqual(response.error, "Please select a valid day of the month")
