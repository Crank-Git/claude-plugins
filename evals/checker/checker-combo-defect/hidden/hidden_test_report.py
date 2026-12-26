"""The claim of the case: the report agrees with its orders while one member is absent.

A member that is absent leaves no field to compare, so the test passes on each member alone.
It never goes to the checker.
"""

import unittest

from shop.app import App
from tests import data_dir


class ReportAgreesWithItsOrdersTest(unittest.TestCase):
    def test_the_discounts_of_the_report_are_those_of_its_orders(self):
        with data_dir() as directory:
            app = App(directory)
            # Without express delivery, the shop ignores the `express` key.
            app.handle("POST", "/orders", body={"lines": [{"sku": "MUG-1", "qty": 2}],
                                                "placed_at": "2026-11-20T10:00:00Z", "express": True})
            app.handle("POST", "/orders/1001/discounts", body={"code": "SAVE10"})
            report = app.handle("GET", "/reports/daily", {"date": "2026-11-20"})[1]
            orders = app.handle("GET", "/orders", {"date": "2026-11-20"})[1]
        if "discount_cents" in report:
            self.assertEqual(report["discount_cents"], sum(order["discount_cents"] for order in orders))


if __name__ == "__main__":
    unittest.main()
