import datetime
import json
from contextlib import contextmanager
from unittest.mock import patch

from django.test import TestCase

from backend.core.service.boto3.handler import BOTO3_HANDLER
from backend.core.service.boto3.scheduler import create_schedule as create_schedule_module
from backend.core.service.boto3.scheduler.create_schedule import create_boto_schedule
from backend.finance.models import InvoiceRecurringProfile
from backend.models import User


# region Fake
class FakeSchedulerExceptions:
    """Mirrors the exception classes exposed by ``boto3.client("scheduler").exceptions``."""

    class ServiceQuotaExceededException(Exception): ...

    class ValidationException(Exception): ...

    class InternalServerException(Exception): ...

    class ConflictException(Exception): ...

    class ResourceNotFoundException(Exception): ...


class FakeSchedulerClient:
    """
    FAKE: a working in-memory replacement of the AWS EventBridge Scheduler client.
    It keeps created schedules in a dict (like the real service would) instead of calling AWS.
    """

    exceptions = FakeSchedulerExceptions

    def __init__(self, raise_error: Exception | None = None, omit_arn: bool = False):
        self.schedules: dict[str, dict] = {}
        self.raise_error = raise_error
        self.omit_arn = omit_arn

    def create_schedule(self, **params):
        if self.raise_error:
            raise self.raise_error
        self.schedules[params["Name"]] = params
        if self.omit_arn:
            return {}
        return {"ScheduleArn": f"arn:aws:scheduler:eu-west-2:123456789012:schedule/{params['GroupName']}/{params['Name']}"}


# endregion


@contextmanager
def aws_handler(client: FakeSchedulerClient | None, initiated: bool = True):
    """Swap the global boto3 handler's state for a fake client (and fixed ARNs/group name)."""
    with (
        patch.object(BOTO3_HANDLER, "initiated", initiated),
        patch.object(BOTO3_HANDLER, "_schedule_client", client, create=True),
        patch.object(BOTO3_HANDLER, "scheduler_lambda_arn", "arn:lambda", create=True),
        patch.object(BOTO3_HANDLER, "scheduler_lambda_access_role_arn", "arn:role", create=True),
        patch.object(BOTO3_HANDLER, "scheduler_invoices_group_name", "invoices-group", create=True),
        # STUB: fixed site url so the webhook endpoint in the payload is deterministic
        patch.object(create_schedule_module, "get_var", return_value="https://myfinances.test"),
    ):
        yield


class CreateBotoScheduleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="sched@example.com", password="pw", email="sched@example.com")
        self.client_fake = FakeSchedulerClient()

    def make_profile(self, **kwargs) -> InvoiceRecurringProfile:
        defaults = {"owner": self.user, "frequency": "weekly", "day_of_week": 2, "status": "paused"}
        defaults.update(kwargs)
        return InvoiceRecurringProfile.objects.create(**defaults)

    # region successful creation
    def test_weekly_profile_creates_schedule_and_marks_profile_ongoing(self):
        profile = self.make_profile(frequency="weekly", day_of_week=2)

        with aws_handler(self.client_fake):
            result = create_boto_schedule(profile)

        self.assertIs(result, True)
        self.assertEqual(len(self.client_fake.schedules), 1)
        name, params = next(iter(self.client_fake.schedules.items()))

        self.assertEqual(params["ScheduleExpression"], "cron(0 7 ? * 3 *)")
        self.assertEqual(params["GroupName"], "invoices-group")
        self.assertEqual(params["FlexibleTimeWindow"], {"Mode": "OFF"})
        self.assertEqual(params["Target"]["Arn"], "arn:lambda")
        self.assertEqual(params["Target"]["RoleArn"], "arn:role")
        self.assertEqual(
            json.loads(params["Target"]["Input"]),
            {"invoice_profile_id": profile.id, "endpoint_url": "https://myfinances.test/webhooks/schedules/receive/recurring_invoices/"},
        )

        profile.refresh_from_db()
        self.assertEqual(profile.status, "ongoing")
        self.assertEqual(str(profile.boto_schedule_uuid), name)
        self.assertEqual(profile.boto_schedule_arn, f"arn:aws:scheduler:eu-west-2:123456789012:schedule/invoices-group/{name}")

    def test_monthly_and_yearly_profiles_use_matching_cron(self):
        cases = [
            (dict(frequency="monthly", day_of_month=15), "cron(0 7 15 * ? *)"),
            (dict(frequency="yearly", day_of_month=1, month_of_year=4), "cron(0 7 1 4 ? *)"),
        ]

        for kwargs, expected_expression in cases:
            with self.subTest(frequency=kwargs["frequency"]):
                client = FakeSchedulerClient()
                with aws_handler(client):
                    self.assertIs(create_boto_schedule(self.make_profile(**kwargs)), True)

                (params,) = client.schedules.values()
                self.assertEqual(params["ScheduleExpression"], expected_expression)

    def test_end_date_is_forwarded_only_when_profile_has_one(self):
        with aws_handler(self.client_fake):
            create_boto_schedule(self.make_profile(end_date=None))
            create_boto_schedule(self.make_profile(end_date=datetime.date(2030, 1, 31)))

        without_end, with_end = self.client_fake.schedules.values()
        self.assertNotIn("EndDate", without_end)
        self.assertEqual(with_end["EndDate"].date(), datetime.date(2030, 1, 31))

    def test_existing_schedule_uuid_is_reused(self):
        profile = self.make_profile(boto_schedule_uuid="11111111-1111-1111-1111-111111111111")

        with aws_handler(self.client_fake):
            create_boto_schedule(profile)

        self.assertEqual(list(self.client_fake.schedules), ["11111111-1111-1111-1111-111111111111"])

    def test_profile_can_be_referenced_by_id(self):
        profile = self.make_profile()

        for reference in (profile.id, str(profile.id)):
            with self.subTest(reference=type(reference).__name__), aws_handler(FakeSchedulerClient()):
                self.assertIs(create_boto_schedule(reference), True)

    # endregion

    # region failures
    def test_unknown_or_inactive_profile_returns_none(self):
        inactive = self.make_profile(active=False)

        with aws_handler(self.client_fake):
            self.assertIsNone(create_boto_schedule(987654))
            self.assertIsNone(create_boto_schedule(inactive.id))

        self.assertEqual(self.client_fake.schedules, {})

    def test_unsupported_argument_type_returns_none(self):
        with aws_handler(self.client_fake):
            self.assertIsNone(create_boto_schedule(3.5))  # type: ignore[arg-type]

    def test_when_aws_is_down_profile_is_paused_and_nothing_is_sent(self):
        profile = self.make_profile(status="ongoing")

        with aws_handler(self.client_fake, initiated=False):
            self.assertIsNone(create_boto_schedule(profile))

        profile.refresh_from_db()
        self.assertEqual(profile.status, "paused")
        self.assertEqual(self.client_fake.schedules, {})

    def test_invalid_cron_input_does_not_call_aws(self):
        profile = self.make_profile(frequency="weekly", day_of_week=None)

        with aws_handler(self.client_fake):
            self.assertIsNone(create_boto_schedule(profile))

        self.assertEqual(self.client_fake.schedules, {})
        profile.refresh_from_db()
        self.assertEqual(profile.status, "paused")

    def test_unknown_frequency_returns_none(self):
        profile = self.make_profile()
        profile.frequency = "daily"

        with aws_handler(self.client_fake):
            self.assertIsNone(create_boto_schedule(profile))

        self.assertEqual(self.client_fake.schedules, {})

    def test_aws_errors_are_swallowed_and_profile_stays_untouched(self):
        for error_class in (
            FakeSchedulerExceptions.ServiceQuotaExceededException,
            FakeSchedulerExceptions.ValidationException,
            FakeSchedulerExceptions.InternalServerException,
            FakeSchedulerExceptions.ConflictException,
            FakeSchedulerExceptions.ResourceNotFoundException,
        ):
            with self.subTest(error=error_class.__name__):
                profile = self.make_profile()

                with aws_handler(FakeSchedulerClient(raise_error=error_class("boom"))):
                    self.assertIsNone(create_boto_schedule(profile))

                profile.refresh_from_db()
                self.assertEqual(profile.status, "paused")
                self.assertFalse(profile.boto_schedule_arn)

    def test_response_without_arn_is_treated_as_failure(self):
        profile = self.make_profile()

        with aws_handler(FakeSchedulerClient(omit_arn=True)):
            self.assertIsNone(create_boto_schedule(profile))

        profile.refresh_from_db()
        self.assertEqual(profile.status, "paused")
        self.assertFalse(profile.boto_schedule_arn)

    # endregion
