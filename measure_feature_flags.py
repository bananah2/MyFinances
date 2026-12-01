import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from backend.core.utils.feature_flags import get_feature_status

PAGE_LOADS = 100
FLAG_CALLS = 1000
FLAG = "areUserEmailsAllowed"
URL = reverse("dashboard")

no_silk = [m for m in settings.MIDDLEWARE if "silk" not in m]
user = get_user_model().objects.filter(is_active=True).first()

with override_settings(MIDDLEWARE=no_silk):
    client = Client(HTTP_HOST="localhost")
    client.force_login(user)
    cache.clear()
    client.get(URL)

    with CaptureQueriesContext(connection) as ctx:
        start = time.perf_counter()
        for _ in range(PAGE_LOADS):
            client.get(URL)
        page_seconds = time.perf_counter() - start

    flag_queries = sum('"backend_featureflags"' in q["sql"] for q in ctx.captured_queries)
    print(f"Page {URL}, {PAGE_LOADS} loads:")
    print(f"  SQL queries total:      {len(ctx.captured_queries)}  ({len(ctx.captured_queries) / PAGE_LOADS:.1f} per page)")
    print(f"  of them featureflags:   {flag_queries}")
    print(f"  avg page time:          {page_seconds / PAGE_LOADS * 1000:.2f} ms")

cache.clear()
get_feature_status(FLAG)  # прогрев
with CaptureQueriesContext(connection) as ctx:
    start = time.perf_counter()
    for _ in range(FLAG_CALLS):
        get_feature_status(FLAG)
    flag_seconds = time.perf_counter() - start

print(f"get_feature_status('{FLAG}'), {FLAG_CALLS} calls:")
print(f"  SQL queries:            {len(ctx.captured_queries)}")
print(f"  avg call time:          {flag_seconds / FLAG_CALLS * 1_000_000:.1f} us")