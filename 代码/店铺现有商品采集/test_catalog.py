import io
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from catalog_import import append_catalog
from collect_status import capture


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.rows = [{"productId": 8, "productSkcId": k, "skcTopStatus": 200,
                      "skcStatus": 11, "skcSiteStatus": 0} for k in [10, 11, 12]]
        self.counts = {"skcTopStatusCountList": [
            {"skcTopStatus": 200, "skcTotal": 3, "skcSecondaryStatusCountList": [
                {"skcSecondaryStatus": 1, "skcTotal": 2},
                {"skcSecondaryStatus": 2, "skcTotal": 1}]},
            {"skcTopStatus": 300, "skcTotal": 0}]}

    def test_paged_filtered_results_and_sku_isolation(self):
        req = Mock(side_effect=[self.counts, *[
            {"pageItems": [dict(row)], "total": n} for row, n in zip(self.rows, (2, 2, 1))]])
        capture(self.rows, 123, req, 1)
        self.assertEqual([r["skcSecondaryStatus"] for r in self.rows], [1, 1, 2])
        self.assertEqual([c.args[1]["page"] for c in req.call_args_list], [1, 1, 2, 1])
        sql = io.BytesIO()
        append_catalog(sql, 123, [(8, self.rows)], None, fallback=datetime.now(timezone.utc))
        self.assertIn(b"'skcTopStatus',300", sql.getvalue())
        self.assertIn(b"11,200,2,0,NULL", sql.getvalue())
        self.assertEqual(sql.getvalue().count(b"INSERT INTO product_status_counts"), 1)

    def test_no_guess_on_overlap(self):
        req = Mock(side_effect=[self.counts, {"total": 2, "pageItems": self.rows[:2]},
                                {"total": 1, "pageItems": self.rows[:1]}])
        with self.assertRaises(ValueError):
            capture(self.rows, 123, req, 500)
        self.assertTrue(all("skcSecondaryStatus" not in r for r in self.rows))

    def test_unknown_code_and_cross_store(self):
        row = dict(self.rows[0], skcTopStatus=789)
        sql = io.BytesIO()
        append_catalog(sql, 123, [(8, [row])], None, fallback=datetime.now(timezone.utc))
        self.assertIn(b"'skcTopStatus',789", sql.getvalue())
        with self.assertRaises(ValueError):
            append_catalog(sql, 123, [(8, [dict(row, mallId=500)])], None,
                           fallback=datetime.now(timezone.utc))
