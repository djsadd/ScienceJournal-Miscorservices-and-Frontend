import asyncio
import unittest

from app.link_check import LinkResult, check_url, is_public_host, summarize, to_prompt


class PublicHostTests(unittest.TestCase):
    def test_internal_addresses_are_refused(self):
        for host in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "[::1]", "localhost", "articles"):
            with self.subTest(host=host):
                self.assertFalse(asyncio.run(is_public_host(host)))

    def test_public_literal_is_allowed(self):
        self.assertTrue(asyncio.run(is_public_host("8.8.8.8")))

    def test_check_url_never_contacts_internal_hosts(self):
        result = asyncio.run(check_url(None, "http://169.254.169.254/latest/meta-data"))
        self.assertEqual(result.status, "blocked")


class ReportTests(unittest.TestCase):
    def test_summary_and_prompt(self):
        results = [
            LinkResult(kind="doi", target="10.1/ok", status="ok", title="Real title", year=2020),
            LinkResult(kind="doi", target="10.1/bad", status="not_found", http_status=404),
            LinkResult(kind="url", target="https://x.org", status="restricted", http_status=403),
        ]
        summary = summarize(results)
        self.assertEqual(summary["checked"], 3)
        self.assertEqual([p["target"] for p in summary["problems"]], ["10.1/bad"])
        prompt = to_prompt(results)
        self.assertIn("НЕ НАЙДЕН", prompt)
        self.assertIn("«Real title»", prompt)


if __name__ == "__main__":
    unittest.main()
