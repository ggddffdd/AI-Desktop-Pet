"""v0.35.0：品牌名→已核实官网入口，杜绝按读音猜域名。"""

import unittest

from app import ai_client, capabilities, site_registry


class SiteRegistryTests(unittest.TestCase):
    def test_chinese_brand_resolves_to_official_agnes_urls(self):
        result = site_registry.lookup("艾根尼斯")
        self.assertTrue(result["found"])
        urls = [site["url"] for site in result["sites"]]
        self.assertIn("https://platform.agnes-ai.com", urls)
        self.assertIn("https://api.agnes-ai.cn", urls)
        self.assertNotIn("aigenesis", str(result))

    def test_multiple_sites_sorted_by_current_api_host(self):
        result = site_registry.lookup("agnes", host_hint="https://apihub.agnes-ai.com/v1")
        self.assertEqual(result["sites"][0]["url"], "https://platform.agnes-ai.com")
        domestic = site_registry.lookup("agnes", host_hint="https://api.agnes-ai.cn/v1")
        self.assertEqual(domestic["sites"][0]["url"], "https://api.agnes-ai.cn")

    def test_unknown_brand_returns_empty_and_no_guess(self):
        result = site_registry.lookup("随便一个没收录的网站")
        self.assertFalse(result["found"])
        self.assertEqual(result["sites"], [])
        self.assertIn("禁止按读音猜域名", result["hint"])

    def test_empty_query_rejected(self):
        result = site_registry.lookup("   ")
        self.assertFalse(result["found"])
        self.assertEqual(result["sites"], [])

    def test_known_url_check_includes_subdomains(self):
        self.assertTrue(site_registry.is_known_url("https://platform.agnes-ai.com/console"))
        self.assertTrue(site_registry.is_known_url("https://www.github.com/xyb"))
        self.assertFalse(site_registry.is_known_url("https://aigenesis.com"))
        self.assertFalse(site_registry.is_known_url("not a url"))

    def test_tool_schema_exposes_site_lookup(self):
        specs = {tool["function"]["name"]: tool["function"] for tool in ai_client.TOOLS}
        self.assertIn("site_lookup", specs)
        self.assertEqual(specs["site_lookup"]["parameters"]["required"], ["query"])
        self.assertFalse(specs["site_lookup"]["parameters"]["additionalProperties"])

    def test_readonly_dispatch_uses_configured_channel_as_hint(self):
        result = ai_client.run_readonly_tool("site_lookup", {"query": "艾根尼斯"})
        self.assertTrue(result["found"])
        self.assertEqual(result["sites"][0]["url"], "https://platform.agnes-ai.com")

    def test_prompt_forbids_pronunciation_guessing(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("网址铁律（v0.35.0）", prompt)
        self.assertIn("site_lookup", prompt)
        self.assertIn("aigenesis.com", prompt)
        self.assertIn("platform.agnes-ai.com", prompt)

    def test_unverified_url_is_flagged_in_confirmation_label(self):
        guessed = "https://aigenesis.com"
        label, _ = capabilities.validate(
            "bsk_navigate", {"url": guessed, "session": "s1"})
        self.assertIn("不在已核实站点表内", label)

        official = "https://platform.agnes-ai.com"
        label, _ = capabilities.validate(
            "bsk_navigate", {"url": official, "session": "s1"})
        self.assertNotIn("不在已核实站点表内", label)

    def test_open_website_label_is_flagged_too(self):
        label, _ = capabilities.validate("open_website", {"url": "https://aigenesis.com"})
        self.assertIn("不在已核实站点表内", label)


if __name__ == "__main__":
    unittest.main()
