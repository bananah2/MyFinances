from django.core.cache import cache
from django.test import TestCase

from backend.core.utils.feature_flags import get_feature_status
from backend.models import FeatureFlags


class DisabledFlagCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_disabled_flag_is_served_from_cache_on_second_call(self):
        FeatureFlags.objects.create(name="labFlag", value=False)
        get_feature_status("labFlag")

        with self.assertNumQueries(0):
            self.assertFalse(get_feature_status("labFlag"))